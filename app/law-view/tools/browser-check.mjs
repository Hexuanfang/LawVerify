import assert from 'node:assert/strict';
import { mkdir,writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { resolve,join } from 'node:path';
import { preview } from 'vite';

const project=resolve(process.argv[2]||'.'), require=createRequire(resolve(process.argv[3]||join(project,'package.json')));
const {chromium}=require('playwright-core');
const output=resolve(process.argv[4]||join(project,'../../.work/law-view-verification'));await mkdir(output,{recursive:true});
const executable=process.env.BROWSER_EXECUTABLE||'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const errors=[],requests=[],results=[];let browser;
const note=(name,result)=>{results.push({name,result});console.log(name,JSON.stringify(result));};
// 使用 Vite 的生产预览服务器提供原始文件、Worker 和字体资源。
const server=await preview({root:project,configFile:join(project,'vite.config.mjs'),preview:{host:'127.0.0.1',port:0,strictPort:true},logLevel:'silent'});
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
  await checkbox.uncheck();
  assert(await page.getByText(/材料有待提交调整/).isVisible());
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
  assert(await page.getByRole('textbox',{name:'解析原文',exact:true}).isVisible());
  await page.getByRole('button',{name:'案件工作台',exact:true}).click();
  await page.locator('.workbench-action .btn').first().click();
  if(width<=850&&!await page.locator('.finding-tabs').isVisible()){await page.getByRole('button',{name:'查看核验详情',exact:true}).click();}
  await page.locator('.finding-tabs').waitFor();
  assert.equal(await page.getByRole('tab',{name:'按材料',exact:true}).count(),0);
  await page.getByRole('button',{name:'处理记录',exact:true}).click();
  assert(await page.getByText('当前处理记录',{exact:true}).isVisible());
  await page.getByRole('button',{name:'证据与反证',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'核验记录',exact:true}).count(),0);
  await screen(page,`review-${width}`);
  await page.getByRole('button',{name:/^补证待办/}).click();
  assert(await page.getByRole('heading',{name:'补证与待重核',exact:true}).isVisible());
  assert.equal(await page.getByRole('button',{name:'导出清单',exact:true}).count(),0);
  await screen(page,`supplements-${width}`);
  await page.getByRole('button',{name:'智能核验',exact:true}).click();
  assert(await page.getByRole('heading',{name:'当前有效回执中的风险',exact:true}).isVisible());
  assert.equal(await page.getByRole('heading',{name:'当前模型输出',exact:true}).count(),0);
  await screen(page,`run-${width}`);
  await page.getByRole('button',{name:'核验报告',exact:true}).click();
  assert(await page.getByRole('heading',{name:'正式导出条件',exact:true}).isVisible());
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
