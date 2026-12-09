/* Real modal/keyboard/async confirmation checks; fixture callbacks only.
 * NODE_PATH exposes puppeteer/sucrase; SSM_CHECK_REACT and SSM_CHECK_REACT_DOM
 * point to local React 18 UMD files. No API, model or hardware is contacted. */
const fs=require('node:fs'),assert=require('node:assert/strict');
const {transform}=require('sucrase'),puppeteer=require('puppeteer');
(async()=>{
  const browser=await puppeteer.launch({headless:true,pipe:true,executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox','--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.setContent('<div id="root"></div>');
    for(const path of [process.env.SSM_CHECK_REACT,process.env.SSM_CHECK_REACT_DOM]){
      assert(path,'Set local React UMD files');await page.addScriptTag({path});
    }
    for(const path of ['app/styles/tokens.css','app/styles/app.css','app/styles/teaching-library.css'])await page.addStyleTag({path});
    if(process.env.SSM_CHECK_FONT){
      await page.evaluate(async data=>{const font=new FontFace('ConfirmationCJK',`url(data:font/otf;base64,${data})`);
        await font.load();document.fonts.add(font);},fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:ConfirmationCJK,system-ui,sans-serif}'});
    }
    for(const path of ['app/src/components/ConfirmationDialog.jsx','app/src/components/TeachingLibrary.jsx'])
      await page.addScriptTag({content:transform(fs.readFileSync(path,'utf8'),{transforms:['jsx'],production:true}).code});
    await page.evaluate(()=>{
      window.__calls=0;window.__cancels=0;window.__mode='unsaved';
      window.__root=ReactDOM.createRoot(document.getElementById('root'));
      function Fixture(){
        const [open,setOpen]=React.useState(false);
        return React.createElement(React.Fragment,null,
          React.createElement('button',{id:'trigger',onClick:()=>setOpen(true)},'打开确认'),
          open && React.createElement(ConfirmationDialog,{
            title:__mode==='unsaved'?'放弃未保存的修改？':__mode==='save'?'保存修改？':'删除“很长的编排名称与共享行为示例”？',
            cancelLabel:__mode==='save'?'放弃':'取消',confirmLabel:__mode==='unsaved'?'放弃':__mode==='save'?'保存更改':'删除',
            danger:__mode!=='save',pendingLabel:'正在删除…',
            onCancel:()=>{__cancels++;setOpen(false);},onConfirm:async()=>{
              __calls++;
              if(__mode==='pending')await new Promise(resolve=>{window.__finish=resolve;});
              if(__mode==='failure')throw new Error('删除未完成，请重试。');
              setOpen(false);
            }}));
      }
      __root.render(React.createElement(Fixture));
    });
    const open=async mode=>{
      await page.evaluate(mode=>{__mode=mode;},mode);await page.click('#trigger');
      await page.waitForSelector('.confirmation-dialog[open]');
    };
    for(const width of [1440,390,320]){
      await page.setViewport({width,height:width===320?300:800});await open('unsaved');
      const view=await page.$eval('.confirmation-dialog',node=>{
        const rect=node.getBoundingClientRect(),style=getComputedStyle(node);
        return {left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom,radius:style.borderRadius,
          shadow:style.boxShadow,labelled:!!document.getElementById(node.getAttribute('aria-labelledby')),
          description:node.getAttribute('aria-describedby'),paragraphs:node.querySelectorAll('p').length,
          actionsLeft:node.querySelector('footer').getBoundingClientRect().left,actionsRight:node.querySelector('footer').getBoundingClientRect().right,
          focused:document.activeElement.textContent,buttons:[...node.querySelectorAll('footer button')].map(button=>({width:button.getBoundingClientRect().width,height:button.getBoundingClientRect().height}))};
      });
      assert(view.left>=0 && view.right<=width && view.top>=0 && view.bottom<=(width===320?300:800));
      assert.equal(view.radius,'16px');assert.notEqual(view.shadow,'none');
      assert(view.labelled);assert.equal(view.description,null);assert.equal(view.paragraphs,0);
      assert.equal(view.focused,'取消');assert.equal(view.buttons.length,2);
      assert(view.buttons.every(button=>button.height>=(width<=640?44:32)));
      if(width>640)assert(view.buttons.every(button=>button.width<=80 && button.height<=34),
        'Desktop confirmation actions stay compact instead of using touch-sized buttons');
      assert(view.buttons.every(button=>button.width<(view.right-view.left)*.4),'Buttons never stretch across the dialog');
      assert(Math.abs((view.actionsLeft+view.actionsRight)-(view.left+view.right))<1,'The compact action group is centered');
      assert(Math.abs(view.buttons[0].width-view.buttons[1].width)<1 && Math.abs(view.buttons[0].height-view.buttons[1].height)<1,
        'Both actions are exactly the same size at every viewport');
      assert.equal(await page.$('.confirmation-dialog__close'),null,'The compact alert has only its two actions');
      if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:`${process.env.SCREENSHOT_DIR}/unsaved-${width}.png`});}
      await page.keyboard.down('Shift');await page.keyboard.press('Tab');await page.keyboard.up('Shift');
      assert.equal(await page.evaluate(()=>document.activeElement.textContent),'放弃','Shift-Tab wraps to the other action');
      await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(()=>document.activeElement.textContent),'取消','Tab keeps keyboard focus inside');
      await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
      assert.equal(await page.evaluate(()=>document.activeElement.id),'trigger');
      assert.equal(await page.evaluate(()=>__calls),0,'Escape preserves unsaved work');
    }
    await page.setViewport({width:390,height:800});await open('save');
    const sizes=await page.$$eval('.confirmation-dialog__actions button',buttons=>buttons.map(button=>{const box=button.getBoundingClientRect();return {width:box.width,height:box.height};}));
    assert(Math.abs(sizes[0].width-sizes[1].width)<1 && Math.abs(sizes[0].height-sizes[1].height)<1,
      'Save and discard actions stay the same size even with different label lengths');
    await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    await open('pending');
    if(process.env.SCREENSHOT_DIR)await page.screenshot({path:`${process.env.SCREENSHOT_DIR}/delete-390.png`});
    await page.$eval('.btn--danger',button=>{button.click();button.click();});
    await page.waitForFunction(()=>document.querySelector('.confirmation-dialog')?.getAttribute('aria-busy')==='true');
    assert.equal(await page.evaluate(()=>__calls),1,'Double clicks reserve only one deletion');
    assert(await page.$$eval('.confirmation-dialog button',buttons=>buttons.every(button=>button.disabled)));
    await page.keyboard.press('Escape');assert(await page.$('.confirmation-dialog[open]'));
    await page.evaluate(()=>__finish());await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    await open('failure');await page.click('.btn--danger');await page.waitForSelector('.confirmation-dialog [role="alert"]');
    assert.equal(await page.$eval('.confirmation-dialog [role="alert"]',node=>node.textContent),'删除未完成，请重试。');
    assert.equal(await page.$eval('.btn--danger',node=>node.disabled),false);
    await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    // The actual behavior-library path also waits for confirmation.
    await page.evaluate(()=>{
      window.trainingProposalOpen=()=>false;window.__removed=[];
      __root.render(React.createElement(TeachingLibrary,{canEdit:true,training:{proposals:[],records:[{
        teaching_id:'fixture-behavior',name:'挥手问候',desired_status:'enabled'}],remove:async record=>__removed.push(record.teaching_id)},
        policies:{policies:[]},workboards:{loaded:true,boards:[],ownedBehaviorIds:[]},onNavigate(){}}));
    });
    const reveal=async()=>{
      await page.waitForSelector('[data-teaching-library-item="fixture-behavior"]');
      await page.focus('[data-teaching-library-item="fixture-behavior"]');await page.keyboard.press('ArrowLeft');
      await page.waitForFunction(()=>document.querySelector('[data-teaching-delete]')?.tabIndex===0);
      await page.$eval('[data-teaching-delete]',button=>button.click());await page.waitForSelector('.confirmation-dialog[open]');
    };
    await reveal();assert.deepEqual(await page.evaluate(()=>__removed),[]);
    await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    assert.deepEqual(await page.evaluate(()=>__removed),[]);
    await reveal();await page.click('.confirmation-dialog__actions button:first-child');
    await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    assert.equal(await page.evaluate(()=>document.activeElement.getAttribute('data-teaching-library-item')),'fixture-behavior',
      'Mouse cancellation restores a visible entry after the swipe delete button folds away');
    assert.deepEqual(await page.evaluate(()=>__removed),[]);
    await reveal();await page.click('.confirmation-dialog .btn--danger');
    await page.waitForFunction(()=>!document.querySelector('.confirmation-dialog'));
    assert.deepEqual(await page.evaluate(()=>__removed),['fixture-behavior']);
    assert.deepEqual(errors,[]);
    console.log('PASS: shared confirmation styling, desktop/mobile/short screens, safe initial focus, Tab/Escape/return focus, one async deletion, busy/error states and real behavior-library confirmation.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
