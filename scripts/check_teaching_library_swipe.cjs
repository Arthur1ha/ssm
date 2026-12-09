/* Real pointer and keyboard checks for the production resource rail. No API,
 * stored training, model or hardware is used. NODE_PATH exposes Puppeteer and
 * Sucrase; SSM_CHECK_REACT / SSM_CHECK_REACT_DOM point to React 18 UMD files. */
const fs=require('node:fs'),assert=require('node:assert/strict');
const {transform}=require('sucrase'),puppeteer=require('puppeteer');
(async()=>{
  const browser=await puppeteer.launch({headless:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage(),errors=[];page.setDefaultTimeout(30000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.setViewport({width:800,height:600,isMobile:false,hasTouch:true});
    await page.setContent('<div id="root"></div>');
    for(const file of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(file,'Set SSM_CHECK_REACT and SSM_CHECK_REACT_DOM to React 18 UMD files');await page.addScriptTag({path:file});
    }
    await page.addStyleTag({path:'app/styles/teaching-library.css'});
    await page.addStyleTag({content:':root{--color-surface-1:#222;--color-danger:#f99;--color-danger-dim:#522;--text-caption:12px;--font-sans:sans-serif}.teaching-library{height:250px}.teaching-library__entry{color:white}.teaching-library__row{user-select:none}'});
    await page.addStyleTag({path:'app/styles/tokens.css'});
    await page.addStyleTag({path:'app/styles/app.css'});
    await page.addScriptTag({content:transform(fs.readFileSync('app/src/components/ConfirmationDialog.jsx','utf8'),{transforms:['jsx'],production:true}).code});
    await page.addScriptTag({content:transform(fs.readFileSync('app/src/components/TeachingLibrary.jsx','utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(()=>{
      window.trainingProposalOpen=()=>false;window.__calls=[];
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      window.__render=(canEdit=true)=>__root.render(React.createElement(TeachingLibrary,{canEdit,
        training:{records:Array.from({length:12},(_,i)=>({teaching_id:'behavior-'+i,name:i?'行为 '+i:'很长的资源名称会换行显示',desired_status:'enabled'})).concat([{teaching_id:'root',name:'白板主图',definition:{graph:{transitions:[{behavior:{teaching_id:'behavior-0'}}]}}}]),proposals:[],
          remove:async entry=>{__calls.push(['remove',entry.teaching_id]);}},
        policies:{policies:[]},workboards:{loaded:true,ownedBehaviorIds:['root'],boards:[{board_id:'board',name:'互动白板',policy_ids:[],behavior_id:'root'}]},
        onNavigate:navigation=>__calls.push(['navigate',navigation])}));
      __render();
    });
    const row='[data-teaching-library-row="behavior-1"]',entry=row+' .teaching-library__entry',remove=row+' .teaching-library__delete';
    await page.waitForSelector(entry);
    assert.equal(await page.$('.teaching-library__more'),null);
    assert.equal(await page.$eval(remove,node=>node.tabIndex),-1);
    const point=async(selector)=>page.$eval(selector,node=>{node.scrollIntoView({block:'nearest'});const r=node.getBoundingClientRect();return{x:r.right-15,y:r.top+r.height/2};});
    const swipe=async(selector,dx,dy=0)=>{const p=await point(selector);await page.mouse.move(p.x,p.y);await page.mouse.down();await page.mouse.move(p.x+dx,p.y+dy,{steps:8});await page.mouse.up();};
    await swipe(entry,-70);
    await page.waitForFunction(selector=>document.querySelector(selector).classList.contains('is-open'),{},row);
    assert.deepEqual(await page.evaluate(()=>__calls),[],'A mouse swipe does not navigate or delete');
    assert.equal(await page.$eval(remove,node=>node.tabIndex),0);
    await new Promise(resolve=>setTimeout(resolve,180));
    const box=await page.$eval(remove,node=>{const r=node.getBoundingClientRect();return {x:r.right-20,y:r.top+r.height/2};});
    await page.mouse.click(box.x,box.y);
    await page.waitForSelector('.confirmation-dialog[open]');
    assert.deepEqual(await page.evaluate(()=>__calls),[],'Opening confirmation does not delete a behavior');
    await page.click('.confirmation-dialog .btn--danger');
    await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    assert.deepEqual(await page.evaluate(()=>__calls),[['remove','behavior-1']],'Only explicit confirmation calls the existing behavior callback');
    await page.focus(entry);await page.keyboard.press('Escape');
    await page.keyboard.press('Delete');
    assert.equal(await page.$eval(row,node=>node.classList.contains('is-open')),true,'Delete key reveals instead of deleting');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.className),'teaching-library__delete');
    await page.keyboard.press('Enter');
    await page.waitForSelector('.confirmation-dialog[open]');
    assert.equal(await page.evaluate(()=>__calls.length),1,'Keyboard deletion also waits for confirmation');
    await page.click('.confirmation-dialog .btn--danger');
    await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    assert.equal(await page.evaluate(()=>__calls.length),2);
    assert.deepEqual((await page.evaluate(()=>__calls)).at(-1),['remove','behavior-1'],'Keyboard reveal, Tab and confirmation use the same removal callback');
    await page.waitForFunction(selector=>document.querySelector(selector).getAttribute('aria-busy')==='false',{},row);
    await page.focus(entry);await page.keyboard.press('Escape');
    assert.equal(await page.$eval(row,node=>node.classList.contains('is-open')),false);
    assert.equal(await page.evaluate(()=>document.activeElement.getAttribute('data-teaching-library-item')),'behavior-1');
    await swipe(entry,-4,30);
    assert.equal(await page.$eval(row,node=>node.classList.contains('is-open')),false,'Vertical intent never reveals deletion');
    // Native touch events exercise Pointer Events and preserve the vertical scroll.
    const client=await page.createCDPSession(),p=await point(entry);
    await client.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:p.x,y:p.y}]});
    for(let i=1;i<=7;i++)await client.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:p.x-i*10,y:p.y}]});
    await client.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
    await page.waitForFunction(selector=>document.querySelector(selector).classList.contains('is-open'),{},row);
    assert.equal((await page.evaluate(()=>__calls)).filter(call=>call[0]==='remove').length,2,'Touch swipe only reveals');
    await page.focus(entry);await page.keyboard.press('Escape');
    const cancel=await point(entry);
    await client.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:cancel.x,y:cancel.y}]});
    await client.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:cancel.x-45,y:cancel.y}]});
    await client.send('Input.dispatchTouchEvent',{type:'touchCancel',touchPoints:[]});
    assert.equal(await page.$eval(row,node=>node.classList.contains('is-open')),false,'Cancellation restores the previous position');
    const board='[data-workboard-library-row="board"]';
    await page.click(board+' [data-workboard-behavior-link="behavior-0"]');
    assert.deepEqual((await page.evaluate(()=>__calls)).at(-1),['navigate',{kind:'record',id:'behavior-0'}],'A board relationship navigates independently of the swipe strip');

    await page.focus(board+' .teaching-library__entry');await page.keyboard.press('ArrowLeft');
    await new Promise(resolve=>setTimeout(resolve,180));
    await page.click(board+' .teaching-library__delete');
    assert.deepEqual((await page.evaluate(()=>__calls)).at(-1),['navigate',{kind:'board',id:'board',action:'delete'}],'Board deletion keeps its existing confirmation route');
    await page.evaluate(()=>__render(false));
    await page.waitForFunction(()=>!document.querySelector('.teaching-library__delete'));
    await page.focus(entry);await page.keyboard.press('Delete');await swipe(entry,-70);
    assert.equal(await page.$eval(row,node=>node.classList.contains('is-open')),false,'Visitors cannot reveal deletion');
    assert.equal(await page.$eval(row+' .teaching-library__swipe',node=>getComputedStyle(node).touchAction),'auto');
    assert.deepEqual(errors,[]);
    console.log('PASS: production rail mouse/touch swipes, click suppression, keyboard reveal, cancellation, vertical intent, original delete callbacks and read-only access.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
