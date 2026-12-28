import assert from 'node:assert/strict';
import { mkdir,writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { resolve,join } from 'node:path';
import { createServer } from 'vite';

const project=resolve(process.argv[2]||'.'), require=createRequire(resolve(process.argv[3]||join(project,'package.json')));
const {chromium}=require('playwright-core');
const output=resolve(process.argv[4]||join(project,'../../.work/law-view-verification'));await mkdir(output,{recursive:true});
const executable=process.env.BROWSER_EXECUTABLE||'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const errors=[],requests=[],results=[];let browser;
const note=(name,result)=>{results.push({name,result});console.log(name,JSON.stringify(result));};
// 演示案卷和示例材料只在开发模式加载。生产包走 specialty-check 的桌面桥接验收。
const server=await createServer({root:project,configFile:join(project,'vite.config.mjs'),server:{host:'127.0.0.1',port:0,strictPort:true},logLevel:'silent'});
await server.listen();
const url=`http://127.0.0.1:${server.httpServer.address().port}/`;
async function session(width=1440,height=900,pausedTask=false){
  const page=await browser.newPage({viewport:{width,height},deviceScaleFactor:1});
  page.setDefaultTimeout(15000);
  page.on('pageerror',error=>errors.push(error.message));
  page.on('request',req=>{if(/^https?:/i.test(req.url())&&!req.url().startsWith(url))requests.push(req.url());});
  await page.addInitScript(({pausedTask})=>{
    sessionStorage.setItem('hengye.react.session.v1',JSON.stringify({mode:'demo',identity:'shenlawyer@example.test'}));
    if(pausedTask){
      const key='prototype-test-task';
      localStorage.setItem('lawverify.tasks.v1',JSON.stringify({[key]:{key,identity:{caseId:'2025-018',documentId:'claim',kind:'review'},state:'paused',updatedAt:'2026-01-01T00:00:00Z'}}));
    }
  },{pausedTask});
  await page.goto(url);
  await page.getByRole('heading',{name:'案件库',exact:true}).waitFor();
  return page;
}
const screen=(page,name)=>page.screenshot({path:join(output,name+'.png'),animations:'disabled'});
async function flow(page,width){
  assert.equal(await page.getByRole('button',{name:/删除案件/}).count(),0);
  await page.getByRole('textbox',{name:'搜索案件',exact:true}).fill('青屿');
  assert.equal(await page.locator('.prototype-case-row').count(),1);
  await page.getByRole('textbox',{name:'搜索案件',exact:true}).fill('');
  await screen(page,`library-${width}`);
  await page.locator('.case-open').first().click();
  assert.equal(await page.getByRole('heading',{name:'案件工作台',exact:true}).count(),1);
  await screen(page,`case-${width}`);
  await page.getByRole('button',{name:'整理材料',exact:true}).click();
  const checkbox=page.getByRole('checkbox',{name:/^纳入 /}).first();
  assert(await checkbox.isChecked());
  if(width>=1024){
    const files=page.locator('.material-directory .material-file');
    await files.first().focus();
    await page.keyboard.press('ArrowDown');
    assert.equal(await files.nth(1).getAttribute('aria-current'),'true');
    await page.keyboard.press('ArrowUp');
    assert.equal(await files.first().getAttribute('aria-current'),'true');
    assert(await checkbox.isChecked());
  }
  await checkbox.uncheck();
  assert(await page.getByText(/材料有待提交调整/).isVisible());
  assert(await page.getByRole('button',{name:'应用材料范围并继续',exact:true}).isEnabled());
  assert.equal(await page.getByRole('button',{name:'确认核验方案',exact:true}).count(),0);
  await page.getByRole('button',{name:'取消修改',exact:true}).click();
  assert(await checkbox.isChecked());
  const category=page.getByRole('combobox',{name:/^分类 /}).first(),previous=await category.inputValue();
  await category.selectOption('合同');
  assert.equal(await category.inputValue(),'合同');
  await page.getByRole('button',{name:'取消修改',exact:true}).click();
  assert.equal(await category.inputValue(),previous);
  await page.getByRole('button',{name:'批量分类',exact:true}).click();
  assert.ok(await page.getByRole('heading',{name:'批量分类当前材料'}).isVisible());
  await page.getByRole('button',{name:'取消',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'并排核对',exact:true}).count(),0);
  assert.equal(await page.getByRole('button',{name:'下载原文件',exact:true}).count(),0);
  await page.locator('.word-host .superdoc-page').first().waitFor();
  await screen(page,`materials-${width}`);
  await page.getByRole('button',{name:'人工修正',exact:true}).click();
  assert(await page.getByRole('textbox',{name:'解析文本',exact:true}).isVisible());
  await page.getByRole('button',{name:'案件工作台',exact:true}).click();
  await page.locator('.workbench-action .btn').first().click();
  if(width<=850&&!await page.locator('.finding-tabs').isVisible()){await page.getByRole('button',{name:'查看核验详情',exact:true}).click();}
  await page.locator('.finding-tabs').waitFor();
  if(width>=1024){
    const search=page.getByLabel('搜索主张',{exact:true});
    const openDirectory=async()=>{
      if(!await search.isVisible())await page.getByRole('button',{name:'打开目录',exact:true}).click();
    };
    await openDirectory();
    await search.fill('书面催款');
    await search.press('Enter');
    await page.locator('.claim-finding-heading h2').filter({hasText:'书面催款'}).waitFor();
    await openDirectory();
    await search.press('Escape');
    assert.equal(await search.inputValue(),'');
    await page.locator('.claim-directory-row').first().click();
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.locator('.claim-directory-row').nth(1).getAttribute('aria-current'),'true');
    await page.keyboard.press('ArrowUp');
  }
  assert.equal(await page.getByRole('tab',{name:'按材料',exact:true}).count(),0);
  await page.getByRole('button',{name:'处理记录',exact:true}).click();
  assert(await page.getByText('当前处理记录',{exact:true}).isVisible());
  await page.getByRole('button',{name:'证据与反证',exact:true}).click();
  const nav=page.getByRole('navigation',{name:'办案流程'});
  assert.deepEqual(await nav.locator('.workflow-step strong').allTextContents(),['材料整理','确认核验','律师复核']);
  assert.equal(await nav.getByRole('button',{name:'核验记录',exact:true}).count(),1);
  const review=nav.getByRole('button',{name:'律师复核',exact:true});
  const progress=await review.innerText();
  await screen(page,`review-${width}`);
  const original=await page.locator('.review-frame .document-pane').elementHandle();
  await page.getByRole('button',{name:'填写意见',exact:true}).click();
  await page.getByLabel('律师复核理由').fill('暂存的复核意见');
  await nav.getByRole('button',{name:'核验报告',exact:true}).click();
  await page.locator('.report-inspector .report-gate-banner').waitFor();
  assert.ok((await page.locator('.report-inspector .prototype-report-content').boundingBox()).height>350);
  assert.equal(await page.getByRole('button',{name:'导出 Word',exact:true}).count(),0);
  await page.waitForTimeout(450);
  await screen(page,`review-report-${width}`);
  await nav.getByRole('button',{name:'返回复核',exact:true}).click();
  await page.locator('.finding-tabs').waitFor();
  assert.ok(await original.evaluate(node=>node.isConnected));
  assert.equal(await page.getByLabel('律师复核理由').inputValue(),'暂存的复核意见');
  await page.getByRole('button',{name:/^补证待办/}).click();
  assert(await page.getByRole('heading',{name:'补证与待重核',exact:true}).isVisible());
  assert.equal(await page.getByRole('button',{name:'导出清单',exact:true}).count(),0);
  await screen(page,`supplements-${width}`);
  await nav.getByRole('button',{name:'核验记录',exact:true}).click();
  assert(await page.getByRole('heading',{name:'当前有效回执中的风险',exact:true}).isVisible());
  assert.equal(await page.getByRole('heading',{name:'当前模型输出',exact:true}).count(),0);
  await screen(page,`run-${width}`);
  await page.getByRole('button',{name:'核验报告',exact:true}).click();
  assert(await page.getByRole('heading',{name:'正式导出条件',exact:true}).isVisible());
  assert.equal(await review.getAttribute('aria-current'),'step');
  assert.equal(await review.innerText(),progress);
  assert.equal(await page.getByRole('heading',{name:'用量与记录',exact:true}).count(),1);
  assert.equal(await page.getByText('查看完整核验报告与历史依据',{exact:true}).count(),0);
  await screen(page,`report-${width}`);
  note('原型工作流 '+width,{材料范围:true,分类:true,原件:true,复核:true,补证:true,报告:true});
}
try{
  browser=await chromium.launch({executablePath:executable,headless:true});
  for(const width of [1440,1024,760]){
    const page=await session(width);
    await flow(page,width);
    await page.close();
  }
  const account=await session();
  await account.getByRole('button',{name:'账号设置',exact:true}).click();
  await account.getByRole('heading',{name:'基本资料',exact:true}).waitFor();
  await account.getByLabel('显示名称').fill('验收律师');
  await account.getByRole('button',{name:'保存资料',exact:true}).click();
  assert(await account.getByText('账号资料已保存',{exact:true}).isVisible());
  await screen(account,'account');
  await account.getByRole('button',{name:'返回案件库',exact:true}).click();
  await account.getByRole('button',{name:'新建案件',exact:true}).click();
  assert(await account.getByRole('heading',{name:'新建案件与批量入卷',exact:true}).isVisible());
  await screen(account,'intake');
  await account.close();
  const tasks=await session(1440,900,true);
  await tasks.getByRole('button',{name:/^任务中心/}).click();
  assert(await tasks.getByRole('heading',{name:'任务中心',exact:true}).isVisible());
  assert(await tasks.getByText(/已暂停/).isVisible());
  assert.equal(await tasks.getByText('案件目录',{exact:true}).count(),0);
  await screen(tasks,'tasks');
  await tasks.close();
  assert.deepEqual(errors,[]);
  assert.deepEqual(requests,[]);
  note('原型验收通过',{widths:[1440,1024,760],account:true,intake:true,tasks:true});
  await writeFile(join(output,'results.json'),JSON.stringify(results,null,2),'utf8');
}finally{
  await browser?.close();
  await server.close();
}
