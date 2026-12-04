import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {mkdir} from 'node:fs/promises';
const project=process.cwd();
const {chromium}=await import(pathToFileURL(path.join(project,'frontend/node_modules/playwright/index.mjs')));
const source=path.join(project,'docs/design/course-library-v1');
const dest=process.argv[2] || path.join(project,'docs/design/course-library-v3/screens');
await mkdir(dest,{recursive:true});
const browser=await chromium.launch({channel:'chrome'});
try {
 const page=await browser.newPage({viewport:{width:1280,height:1000},deviceScaleFactor:1,colorScheme:'light'});
 await page.route('https://**',route=>route.abort());
 await page.goto(pathToFileURL(path.join(source,'existing-pages-reference.html')).href);
 await page.locator('.cr-next').waitFor();
 await page.locator('[data-page=assistant]').click();
 await page.locator('.cr-main').evaluate(main=>{
    main.style.display='flex';
    main.style.flexDirection='column';
    main.style.paddingBottom='24px';
    const chat=main.querySelector('.cr-chat');
    Object.assign(chat.style,{width:'100%',flex:'1',minHeight:'0'});
    const messages=main.querySelector('.cr-messages');
    Object.assign(messages.style,{flex:'1',minHeight:'0',overflowY:'auto'});
    const tools=main.querySelector('.cr-conversation');
    const history=tools.lastElementChild;
    const group=document.createElement('div');group.style.display='flex';group.style.gap='12px';
    for(const text of ['新会话','安排持续约束','会话记录','选择资料']){
      const button=history.cloneNode(true);button.textContent=text;group.append(button);
    }
    history.replaceWith(group);
    main.querySelector('.cr-page-head .cr-actions').textContent='待确认';
    main.querySelector('.cr-proposal').remove();
 });
 await page.locator('.cr-window').screenshot({path:path.join(dest,'assistant-desktop.png')});
 await page.goto(pathToFileURL(path.join(source,'reference-preview.html')).href);
 const frame=page.frameLocator('iframe');
 await frame.locator('#cp-files .cp-file').first().waitFor();
 await page.locator('iframe').evaluate(e=>Object.assign(e.style,{width:'1280px',height:'782px'}));
 await frame.locator('.cp-window').evaluate(e=>Object.assign(e.style,{height:'782px',border:'0',borderRadius:'0'}));
 await frame.locator('.cp-toolbar').evaluate(el=>{
    const folders=document.createElement('details');
    const summary=document.createElement('summary');summary.textContent='文件夹';summary.style.padding='10px 0';folders.append(summary);
    Object.assign(folders.style,{fontSize:'13px',color:'var(--cp-muted)',marginBottom:'16px'});
    el.before(folders);
 });
 await frame.locator('.cp-window').screenshot({path:path.join(dest,'knowledge-desktop.png')});
}finally{await browser.close()}
