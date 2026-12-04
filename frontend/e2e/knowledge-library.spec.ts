import {test,expect,type Page} from '@playwright/test';

async function enter(page:Page){
 await page.goto('/');await page.getByRole('button',{name:'创建账号',exact:true}).click();
 await page.getByLabel('邮箱').fill(`library-${crypto.randomUUID()}@example.com`);await page.getByLabel('密码').fill('Student!Password2026');
 await page.getByRole('button',{name:'注册并登录'}).click();await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
}
async function seed(page:Page){
 return page.evaluate(async()=>{
  const csrf=(await(await fetch('/api/csrf')).json()).csrf_token;
  const write=async(path:string,body:any)=>{const r=await fetch('/api'+path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(body)});if(!r.ok)throw Error(await r.text());return r.json();};
  const d=await write('/drafts/timetable',{semester_label:'合成学期',courses:[{source_key:'math',name:'高等数学',weekday:1,weeks:[1,2],periods:[1],location:'A101'},{source_key:'physics',name:'大学物理',weekday:2,weeks:[1,2],periods:[1],location:'A102'}]});
  await write('/drafts/'+d.id+'/confirm',{revision:d.revision});
  const courses=await(await fetch('/api/courses')).json();
  for(const name of ['微积分讲义.md','课堂笔记.txt']){
   const form=new FormData();form.append('file',new File(['本章作业：完成微积分练习。'],name,{type:'text/plain'}));
   const r=await fetch('/api/knowledge/documents',{method:'POST',headers:{'X-CSRF-Token':csrf,'Idempotency-Key':crypto.randomUUID()},body:form});if(!r.ok)throw Error(await r.text());
  }
  return courses;
 });
}

test('chat previews a complete organization and applies it only after approval', async ({page})=>{
 await enter(page);
 await seed(page);
 const inventory=async()=>page.request.get('/api/knowledge/library').then(response=>response.json());
 const folders=async()=>page.request.get('/api/knowledge/folders').then(response=>response.json());
 const initial=await inventory();
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'助手',exact:true}).click();
 const send=async()=>{
  await page.getByLabel('给助手的消息').fill('把两份资料整理到复习课题');
  await page.getByRole('button',{name:'发送',exact:true}).click();
 };
 const approval=page.getByRole('region',{name:'助手操作确认'});
 const preview=approval.locator('[aria-label="资料整理预览"]');
 await send();
 await expect(preview).toContainText('复习课题（课题）');
 await expect(preview).toContainText('微积分讲义.md');
 await expect(preview).toContainText('课堂笔记.txt');
 await expect(preview.getByText('未放入文件夹 → 复习课题',{exact:true})).toHaveCount(2);
 expect(await folders()).toEqual([]);
 expect(await inventory()).toEqual(initial);
 await approval.getByRole('button',{name:'拒绝',exact:true}).click();
 await expect(page.locator('.message.assistant').last()).toContainText('已取消资料整理');
 expect(await folders()).toEqual([]);
 expect(await inventory()).toEqual(initial);

 await send();
 await expect(preview).toBeVisible();
 await page.reload();
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'助手',exact:true}).click();
 await expect(preview).toContainText('课堂笔记.txt');
 await approval.getByRole('button',{name:'批准并执行',exact:true}).click();
 await expect(page.locator('.message.assistant').last()).toContainText('资料整理已完成');
 const created=await folders();
 expect(created).toHaveLength(1);
 expect(created[0].path).toBe('复习课题');
 expect((await inventory()).items.map((item:{data:{folder_id:string}})=>item.data.folder_id)).toEqual([created[0].id,created[0].id]);
});

test('nested folder selection scopes the next question without sending automatically',async({page})=>{
 await enter(page); await seed(page);
 const other=await page.evaluate(async()=>{
  const csrf=(await(await fetch('/api/csrf')).json()).csrf_token;
  const response=await fetch('/api/knowledge/folders',{method:'POST',
   headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,'Idempotency-Key':crypto.randomUUID()},
   body:JSON.stringify({name:'别的文件夹'})});
  if(!response.ok)throw new Error(await response.text());
  return response.json();
 });
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();
 await page.locator('.kb-folders > summary').click();
 await page.getByRole('button',{name:'新建文件夹',exact:true}).click();
 await page.getByLabel('文件夹名称').fill('复习课题');
 await page.getByLabel('文件夹类型',{exact:true}).selectOption('project');
 await page.getByRole('button',{name:'保存文件夹',exact:true}).click();
 await expect(page.getByRole('button',{name:'复习课题 课题'})).toHaveAttribute('aria-pressed','true');
 await page.getByRole('button',{name:'新建文件夹',exact:true}).click();
 await page.getByLabel('文件夹名称').fill('子目录');
 await page.getByRole('button',{name:'保存文件夹',exact:true}).click();
 await expect(page.getByRole('button',{name:'子目录 文件夹'})).toHaveAttribute('aria-pressed','true');

 await page.getByRole('button',{name:'所有文件夹',exact:true}).click();
 for(const [filename,folder] of [['微积分讲义.md','复习课题 / 子目录'],['课堂笔记.txt',other.path]]){
  await page.getByRole('button',{name:`查看 ${filename}`,exact:true}).click();
  const detail=page.getByRole('dialog',{name:'文件详情'});
  await detail.getByLabel('所属文件夹',{exact:true}).selectOption({label:folder});
  await detail.getByRole('button',{name:'保存文件夹归属',exact:true}).click();
  await expect(detail.getByRole('status')).toContainText('文件夹设置已保存');
  await detail.getByRole('button',{name:'关闭文件详情'}).click();
 }
 await page.getByRole('button',{name:'复习课题 课题'}).click();
 await expect(page.locator('.kb-file')).toHaveCount(1);
 await expect(page.getByRole('button',{name:'查看 微积分讲义.md'})).toBeVisible();
 const folders=await page.request.get('/api/knowledge/folders').then(response=>response.json());
 const parent=folders.find((folder:{name:string})=>folder.name==='复习课题');
 let sends=0;
 page.on('request',request=>{if(request.method()==='POST'&&request.url().endsWith('/api/agent/runs'))sends++;});
 await page.getByRole('button',{name:'用这个文件夹提问'}).click();
 await expect(page.getByLabel('已选资料文件夹')).toContainText('复习课题');
 expect(sends).toBe(0);
 await page.getByLabel('给助手的消息').fill('资料里的作业是什么');
 const run=page.waitForRequest(request=>request.method()==='POST'&&request.url().endsWith('/api/agent/runs'));
 await page.getByRole('button',{name:'发送',exact:true}).click();
 expect((await run).postDataJSON().folder_id).toBe(parent.id);
 await expect(page.locator('.message.assistant').last()).toContainText('微积分讲义.md');
 await expect(page.locator('.message.assistant').last()).not.toContainText('课堂笔记.txt');
});

test('standalone library preserves all files, groups the sidebar and reclassifies a real source',async({page})=>{
 await enter(page);const courses=await seed(page);const math=courses.find((c:any)=>c.data.name==='高等数学');
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();
 await expect(page.getByRole('heading',{name:'课程资料',exact:true})).toBeVisible();await expect(page.locator('.kb-file')).toHaveCount(2);
 const assistant=await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'助手',exact:true}).boundingBox();const today=await page.getByRole('button',{name:'今日',exact:true}).boundingBox();expect(today!.y-assistant!.y-assistant!.height).toBeGreaterThanOrEqual(39);
 await page.getByRole('button',{name:'查看 微积分讲义.md',exact:true}).click();const detail=page.getByRole('dialog',{name:'文件详情',exact:true});
 await expect(detail).toContainText('段落1');await detail.getByLabel('所属课程',{exact:true}).selectOption(math.id);await detail.getByRole('button',{name:'保存分类',exact:true}).click();await expect(detail).toContainText('分类已更新');
 await detail.getByRole('button',{name:'关闭文件详情',exact:true}).click();await page.getByRole('button',{name:'高等数学 1',exact:true}).click();await expect(page.locator('.kb-file')).toHaveCount(1);
 await page.reload();await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await expect(page.locator('.kb-file')).toHaveCount(2);
});

test('using a saved file opens assistant with an attachment and never sends automatically',async({page})=>{
 await enter(page);await seed(page);let runs=0;page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/agent/runs'))runs++});
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await page.getByRole('button',{name:'查看 微积分讲义.md',exact:true}).click();
 await page.getByRole('button',{name:'用这份资料提问',exact:true}).click();await expect(page.getByRole('heading',{name:'助手',exact:true})).toBeVisible();await expect(page.getByLabel('已选课程资料')).toContainText('微积分讲义.md');expect(runs).toBe(0);
 await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page.locator('.message.assistant').last()).toContainText('微积分');expect(runs).toBe(1);
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await expect(page.locator('.kb-file')).toHaveCount(2);
});

test('library upload keeps failed files retryable and narrow windows retain stationary navigation',async({page})=>{
 await enter(page);await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();
 await page.getByRole('button',{name:'上传资料',exact:true}).click();const dialog=page.getByRole('dialog',{name:'上传资料',exact:true});
 await dialog.getByLabel('选择资料文件',{exact:true}).setInputFiles([{name:'成功.md',mimeType:'text/markdown',buffer:Buffer.from('有效讲义')},{name:'失败.pdf',mimeType:'application/pdf',buffer:Buffer.from('not pdf')}]);
 await dialog.getByRole('button',{name:'添加到资料库',exact:true}).click();await expect(dialog).toContainText('失败.pdf');await expect.poll(()=>page.request.get('/api/knowledge/library').then(r=>r.json()).then(d=>d.all_count)).toBe(1);
 await dialog.getByRole('button',{name:'关闭上传资料',exact:true}).click();await expect(page.locator('.kb-file')).toHaveCount(1);
 for(const width of [1280,768,390,320]){
  await page.setViewportSize({width,height:782});const sidebar=await page.locator('.workspace-sidebar').boundingBox();await page.locator('#workspace-content').evaluate(el=>el.scrollTop=500);const after=await page.locator('.workspace-sidebar').boundingBox();expect(after!.y).toBe(sidebar!.y);
  expect(await page.locator('#workspace-content').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
 }
});

test('a delayed selected source cannot attach to a newly created conversation',async({page})=>{
 await enter(page);await seed(page);await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await page.getByRole('button',{name:'查看 微积分讲义.md',exact:true}).click();
 await expect(page.getByRole('dialog',{name:'文件详情'})).toContainText('段落1');let release!:()=>void;const wait=new Promise<void>(r=>release=r);let seen=false;
 await page.route('**/api/knowledge/sources/*',async route=>{if(route.request().method()==='GET'){seen=true;const response=await route.fetch();await wait;await route.fulfill({response});}else await route.continue();});
 await page.getByRole('button',{name:'用这份资料提问',exact:true}).click();await expect.poll(()=>seen).toBe(true);
 await page.getByRole('button',{name:'新会话',exact:true}).click();await expect.poll(()=>page.request.get('/api/agent/threads').then(r=>r.json()).then(d=>d.length)).toBe(1);release();
 await page.waitForTimeout(250);await expect(page.getByLabel('已选课程资料')).toHaveCount(0);
});

test('lost upload response locks its course and retries the original operation once',async({page})=>{
 await enter(page);await seed(page);await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();let lost=false;
 await page.route('**/api/knowledge/documents',async route=>{if(!lost){lost=true;await route.fetch();await route.abort('failed');}else await route.continue();});
 await page.getByRole('button',{name:'上传资料',exact:true}).click();const dialog=page.getByRole('dialog',{name:'上传资料',exact:true});await dialog.getByLabel('选择资料文件').setInputFiles({name:'响应丢失.md',mimeType:'text/markdown',buffer:Buffer.from('作业说明')});await dialog.getByRole('button',{name:'添加到资料库'}).click();
 await expect(dialog.getByRole('button',{name:'重试失败文件'})).toBeVisible();await expect(dialog.getByLabel('所属课程',{exact:true})).toBeDisabled();await dialog.getByRole('button',{name:'重试失败文件'}).click();await expect(dialog).toBeHidden();
 expect((await page.request.get('/api/knowledge/library').then(r=>r.json())).all_count).toBe(3);
});

test('deleting the only final-page item reveals a valid remaining page',async({page})=>{
 await enter(page);await seed(page);const original=await page.request.get('/api/knowledge/library').then(r=>r.json());const real=original.items[0];let deleted=false;
 await page.route('**/api/knowledge/library?*',async route=>{const url=new URL(route.request().url());const offset=Number(url.searchParams.get('offset')||0);const fake=Array.from({length:50},(_,i)=>({...real,id:'synthetic-'+i,data:{...real.data,filename:'合成资料'+i+'.md'}}));if(!deleted)fake.push(real);await route.fulfill({json:{...original,all_count:fake.length,total:fake.length,items:fake.slice(offset,offset+50)}});});
 page.on('dialog',d=>d.accept());page.on('response',r=>{if(r.request().method()==='DELETE'&&r.url().includes(real.id))deleted=true;});
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await page.getByRole('button',{name:'下一页'}).click();await page.getByRole('button',{name:'查看 '+real.data.filename,exact:true}).click();await page.getByRole('button',{name:'删除资料',exact:true}).click();await expect(page.getByRole('dialog',{name:'文件详情'})).toBeHidden();await expect(page.locator('.kb-file')).toHaveCount(50);
});

test('course changes discard delayed text searches and successful web saves use fresh operation keys',async({page})=>{
 await enter(page);await seed(page);await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();await page.getByText('网页资料与正文检索',{exact:true}).click();
 let release!:()=>void;const pending=new Promise<void>(r=>release=r);let seen=false;
 await page.route('**/api/knowledge/search',async route=>{seen=true;await pending;await route.fulfill({json:{mode:'keyword',items:[{source_id:'old',title:'迟到旧课程内容',location:'段落1',text:'不应出现在新筛选中'}]}});});
 await page.getByLabel('检索资料正文').fill('作业');await page.getByRole('button',{name:'检索正文',exact:true}).click();await expect.poll(()=>seen).toBe(true);await page.getByRole('button',{name:'未分类 2',exact:true}).click();release();await page.waitForTimeout(200);await expect(page.getByText('迟到旧课程内容',{exact:true})).toHaveCount(0);
 const keys:string[]=[];await page.route('**/api/knowledge/web',async route=>{keys.push(route.request().headers()['idempotency-key']);await route.fulfill({json:{id:'synthetic-web-'+keys.length,revision:1}});});
 for(let i=0;i<2;i++){await page.getByLabel('保存公开网页').fill('https://example.com/notes');await page.getByRole('button',{name:'保存网页',exact:true}).click();await expect(page.getByLabel('保存公开网页')).toHaveValue('');}
 expect(keys).toHaveLength(2);expect(keys[0]).not.toBe(keys[1]);
});


test('unclassified body search sends the same scope as the file list',async({page})=>{
 await enter(page);await seed(page);
 await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true}).click();
 await page.getByRole('button',{name:'未分类 2',exact:true}).click();await page.getByText('网页资料与正文检索',{exact:true}).click();
 const response=page.waitForResponse(r=>r.url().endsWith('/api/knowledge/search')&&r.request().method()==='POST');
 await page.getByLabel('检索资料正文').fill('微积分');await page.getByRole('button',{name:'检索正文',exact:true}).click();
 const result=await response;expect(result.request().postDataJSON()).toMatchObject({unclassified:true});expect((await result.json()).items).toHaveLength(2);
});

test('paper metadata opt-in persists and both bibliography formats can be imported and copied',async({page,context})=>{
 await context.grantPermissions(['clipboard-read','clipboard-write']);
 await enter(page);
 await seed(page);
 const libraryNav=page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'课程资料',exact:true});
 await libraryNav.click();

 await page.getByRole('button',{name:'查看 微积分讲义.md',exact:true}).click();
 const detail=page.getByRole('dialog',{name:'文件详情'});
 await expect(detail.getByText('原文片段 · 段落1')).toBeVisible();
 await expect(detail.getByRole('button',{name:'复制 BibTeX'})).toHaveCount(0);
 await detail.getByRole('button',{name:'关闭文件详情'}).click();

 const upload=page.getByRole('dialog',{name:'上传资料'});
 const openUpload=()=>page.getByRole('button',{name:'上传资料',exact:true}).click();
 const optIn=upload.getByRole('checkbox',{name:'自动联网补全论文信息'});
 await openUpload();
 await expect(optIn).toBeEnabled();
 await expect(optIn).not.toBeChecked();
 const saved=page.waitForResponse(response=>response.request().method()==='PUT'&&response.url().endsWith('/api/knowledge/paper-enrichment'));
 await optIn.click();
 expect((await saved).ok()).toBe(true);
 await expect(optIn).toBeChecked();
 await page.reload();
 await libraryNav.click();
 await openUpload();
 await expect(optIn).toBeChecked();

 await upload.getByLabel('选择资料文件').setInputFiles([
  {name:'references.bib',mimeType:'application/x-bibtex',buffer:Buffer.from(
   '@article{one,title={合成论文甲},author={Jane Doe and 张三},journal={联调学报},year={2026}}\n@misc{two,title={合成论文乙}}'
  )},
  {name:'references.ris',mimeType:'application/x-research-info-systems',buffer:Buffer.from(
   'TY  - CPAPER\nTI  - 合成会议论文\nAU  - Example, Alice\nER  -\n'
  )},
 ]);
 await upload.getByRole('button',{name:'添加到资料库'}).click();
 await expect(upload).toBeHidden();
 await expect(page.locator('.kb-file')).toHaveCount(5);
 await expect(page.getByRole('button',{name:'查看 合成会议论文',exact:true})).toBeVisible();
 await page.getByRole('button',{name:'查看 合成论文甲',exact:true}).click();

 await expect(detail.getByRole('region',{name:'论文信息'})).toContainText('联调学报');
 await detail.getByRole('button',{name:'复制 BibTeX',exact:true}).click();
 await expect(detail.getByRole('status')).toHaveText('已复制 BibTeX');
 expect(await page.evaluate(()=>navigator.clipboard.readText())).toContain('author = {Jane Doe and 张三}');
 await detail.getByRole('button',{name:'复制 GB/T 7714',exact:true}).click();
 await expect(detail.getByRole('status')).toHaveText('已复制 GB/T 7714');
 expect(await page.evaluate(()=>navigator.clipboard.readText())).toContain('DOE J, 张三. 合成论文甲[J]. 联调学报, 2026.');
});
