'use strict';
const $ = id => document.getElementById(id);
let state, token = '', models = [], online = false, pending = false, gridKey = '', displayedAlert = null;
let toastTimer, settingsToken = '', stopPending = false;
let settingsData = null, jogStep = 10;
const phases = {select_model:'等待选择型号',starting:'正在初始化',ready:'准备就绪',downloading:'正在下载',parking:'返回操作位',complete:'本批已完成',marking:'正在定位',error:'工装异常',shutdown:'正在关机',stopping:'正在停止',stopped:'已停止',setup:'等待初始化',calibrating:'手动校准'};
const icons = {pending:'▣',running:'↓',success:'✓',failed:'×',marked:'＋'};
const labels = {pending:'待下载',running:'下载中',success:'成功',failed:'失败，点击定位',marked:'已定位，可再次定位'};
function toast(message){$('toast').textContent=message;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,4500);}
async function request(path, data){
  const options = data === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-Fixture-Token':token,'X-Settings-Token':settingsToken},body:JSON.stringify(data)};
  const response=await fetch(path,options); const result=await response.json();
  if(!response.ok) throw new Error(result.error || '请求失败');
  return result;
}
async function action(path, data={}){
  if(pending) return null;
  pending=true;render();
  try{const result=await request(path,data);if(result.state) state=result.state;return result;}
  catch(error){
    if(path==='/api/select'&&$('models-dialog').open){
      $('models-count').textContent=error.message;
      $('models-count').classList.add('error');
    }else toast(error.message);
    return null;
  }
  finally{pending=false;render();}
}
function elapsed(seconds){seconds=Math.floor(seconds);return `${String(Math.floor(seconds/60)).padStart(2,'0')}:${String(seconds%60).padStart(2,'0')}`;}
function render(){
  $('connection-dot').className='dot '+(online?'online':'offline');
  $('connection-label').textContent=online?'工装服务已连接':'连接已断开';
  if(!state) return;
  const blocked=!online||pending||state.busy||!!state.calibration||!!state.usb_setup;
  $('simulation').hidden=!state.simulate;
  $('fixture-identity').textContent='工装 SN：'+(state.fixture_sn||'未配置');
  $('fixture-identity').title=state.fixture_sn||'未配置';
  const panel=state.panel;
  $('model-name').textContent=panel?state.model+'.json':'请选择 PCB 型号';
  $('model-name').title=$('model-name').textContent;
  const [nx,ny]=panel?.pcb_count_x_y||[0,0];
  $('layout-label').textContent=panel?`${ny} 列 × ${nx} 行 · ${nx*ny} 块 PCB`:'未加载';
  $('mirror-label').textContent=panel?'镜像 '+String(panel.download_index).padStart(4,'0'):'镜像 —';
  $('model-recovery').hidden=!!panel;
  $('model-issue').textContent=state.model_issue||'';
  $('pcb-grid').hidden=!panel;
  $('choose-model').disabled=blocked;
  $('model-btn').disabled=blocked;
  $('settings-btn').disabled=!online||pending||state.phase==='shutdown';
  $('calibrate-btn').disabled=blocked||!panel;
  $('confirm-calibrate').disabled=blocked||!panel;
  $('shutdown-btn').disabled=blocked;
  $('start-btn').disabled=blocked||!state.initialized;
  $('stop-btn').disabled=!online||stopPending||['stopping','shutdown'].includes(state.phase)||(!state.can_stop&&!state.busy);
  $('stop-label').textContent=state.phase==='stopping'?'停止中':'停止';
  $('confirm-shutdown').disabled=blocked;
  $('retry-btn').hidden=state.phase!=='error'||!panel;
  $('retry-btn').disabled=blocked;
  $('start-label').textContent=state.busy?'请等待…':['complete','stopped'].includes(state.phase)?'开始新批':'开始下载';
  $('phase-title').textContent=phases[state.phase]||state.phase;
  $('batch-number').textContent=state.batch_id?`批次 ${String(state.batch_id).padStart(3,'0')}`:'待开始';
  $('completed-count').textContent=state.completed;$('total-count').textContent=nx*ny;
  const percent=panel?Math.round(state.completed/(nx*ny)*100):0;
  $('progress-fill').style.width=percent+'%';$('progress-percent').textContent=percent+'%';
  $('elapsed').textContent=elapsed(state.elapsed);
  $('success-count').textContent=state.success;$('failed-count').textContent=state.failed;
  $('marked-count').textContent=`${state.marked} / ${state.failed}`;
  $('status-message').textContent=online?(state.error||state.message):'连接断开，正在自动重连。请勿重复操作。';
  $('status-message').classList.toggle('error',!!state.error||!online);
  $('hint-text').textContent=!panel?'文件已改名时，请选择新文件名。缺少文件时，请先将 JSON 放入 pcb 目录。':
    state.selected_cell?`十字光标位于 [${state.selected_cell.join(', ')}]，请贴上标签；橙色代表已定位。`:'下载完成后，点击红色 PCB，十字光标将定位到对应位置。';
  const key=`${state.model}/${nx}/${ny}`;
  if(gridKey!==key){
    gridKey=key;const grid=$('pcb-grid');grid.replaceChildren();grid.style.setProperty('--cols',ny);grid.style.setProperty('--rows',nx);
    for(const cell of state.cells){
      const button=document.createElement('button');button.id=`pcb-${cell.x}-${cell.y}`;button.className='pcb';
      // X 对应屏幕行，Y 对应屏幕列；硬件坐标仍使用原始 [x,y]。
      button.style.gridRow=cell.x+1;button.style.gridColumn=cell.y+1;
      const icon=document.createElement('span');icon.className='pcb-icon';
      const coordinate=document.createElement('span');coordinate.className='pcb-coordinate';coordinate.textContent=`${cell.x}, ${cell.y}`;
      button.append(icon,coordinate);button.addEventListener('click',()=>action('/api/mark',{x:cell.x,y:cell.y}));grid.append(button);
    }
  }
  for(const cell of state.cells){
    const button=$(`pcb-${cell.x}-${cell.y}`);
    button.className='pcb '+cell.status+(state.selected_cell?.[0]===cell.x&&state.selected_cell?.[1]===cell.y?' current':'');
    button.firstChild.textContent=icons[cell.status];button.disabled=blocked||!state.initialized||!['failed','marked'].includes(cell.status);
    button.setAttribute('aria-label',`PCB [${cell.x}, ${cell.y}] ${labels[cell.status]}`);
  }
  renderSettings();
  renderEndurance();
  renderNetworkSettings();
  if(state.alert_id!==null&&state.alert_id!==displayedAlert&&!state.calibration&&!state.usb_setup){
    displayedAlert=state.alert_id;$('alert-count').textContent=state.failed;
    for(const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    $('failure-dialog').showModal();
  }
  if(state.alert_id===null){displayedAlert=null;if($('failure-dialog').open)$('failure-dialog').close();}
  renderWorkOrder();
}
function renderModels(){
  const text=$('model-search').value.toLowerCase();const list=$('models-list');list.replaceChildren();
  const filtered=models.filter(name=>(name+'.json').toLowerCase().includes(text));
  $('models-count').classList.remove('error');
  $('models-count').textContent=`显示 ${filtered.length} / ${models.length} 个文件 · 上下滑动浏览`;
  const fragment=document.createDocumentFragment();
  for(const model of filtered){
    const button=document.createElement('button');button.className='model-option'+(state.model===model?' selected':'');
    const title=document.createElement('span');title.textContent=model+'.json';button.append(title);
    const badge=document.createElement('b');badge.textContent=state.model===model?'✓':'→';button.append(badge);
    button.addEventListener('click',async()=>{const result=await action('/api/select',{model});if(result)$('models-dialog').close();});fragment.append(button);
  }
  list.append(fragment);list.scrollTop=0;
  if(!list.children.length){const empty=document.createElement('p');empty.className='dialog-note';empty.textContent=models.length?'未找到匹配的 PCB 文件':'pcb 目录中没有 JSON 文件，请添加文件后重新打开列表。';list.append(empty);}
}
for(const [id,direction] of [['models-up',-1],['models-down',1]]){
  $(id).addEventListener('click',()=>{const list=$('models-list');list.scrollBy({top:direction*list.clientHeight*.85,behavior:'smooth'});});
}
$('model-btn').addEventListener('click',async()=>{try{models=(await request('/api/models')).models;$('model-search').value='';renderModels();$('models-dialog').showModal();}catch(error){toast(error.message);}});
$('choose-model').addEventListener('click',()=>$('model-btn').click());
$('model-search').addEventListener('input',renderModels);
$('clear-search').addEventListener('click',()=>{$('model-search').value='';renderModels();});
$('start-btn').addEventListener('click',()=>action('/api/start'));
// Stop is independent of the ordinary request lock so it remains available
// even while a start/calibrate/mark HTTP request is still pending.
async function stopFixture(){
  if(stopPending)return;
  stopPending=true;render();
  try{const result=await request('/api/stop',{});if(result.state)state=result.state;}
  catch(error){toast(error.message);}
  finally{stopPending=false;render();}
}
$('stop-btn').addEventListener('click',stopFixture);

$('calibrate-btn').addEventListener('click',()=>$('calibrate-dialog').showModal());
$('retry-btn').addEventListener('click',()=>$('calibrate-dialog').showModal());
$('confirm-calibrate').addEventListener('click',async()=>{const result=await action('/api/initialize',{confirmed:true});if(result)$('calibrate-dialog').close();});
$('settings-btn').addEventListener('click',()=>{$('password-input').value='';$('password-error').textContent='';$('password-dialog').showModal();});
$('back-btn').addEventListener('click',()=>{settingsToken='';$('settings-page').hidden=true;$('main-page').hidden=false;});
$('shutdown-btn').addEventListener('click',()=>$('shutdown-dialog').showModal());
$('confirm-shutdown').addEventListener('click',async()=>{const result=await action('/api/shutdown',{confirmed:true});if(result)$('shutdown-dialog').close();});
async function acknowledge(){const result=await action('/api/acknowledge',{alert_id:displayedAlert});if(result)$('failure-dialog').close();}
$('dismiss-failures').addEventListener('click',acknowledge);
$('failure-dialog').addEventListener('cancel',event=>{event.preventDefault();acknowledge();});
for(const button of document.querySelectorAll('[data-close]'))button.addEventListener('click',()=>$(button.dataset.close).close());
$('keypad').addEventListener('click',event=>{const key=event.target.dataset.key;if(!key)return;const input=$('password-input');input.value=key==='clear'?'':key==='back'?input.value.slice(0,-1):input.value+key;$('password-error').textContent='';});
async function unlock(){
  $('unlock-btn').disabled=true;
  try{const result=await request('/api/unlock',{password:$('password-input').value});settingsToken=result.settings_token;
    const response=await fetch('/api/settings',{headers:{'X-Settings-Token':settingsToken}});if(!response.ok)throw new Error('密码验证已过期');settingsData=await response.json();
    $('password-dialog').close();$('password-input').value='';$('main-page').hidden=true;$('settings-page').hidden=false;render();
  }catch(error){$('password-error').textContent=error.message;$('password-input').value='';}
  finally{$('unlock-btn').disabled=false;}
}
$('unlock-btn').addEventListener('click',unlock);$('password-input').addEventListener('keydown',event=>{if(event.key==='Enter')unlock();});
function renderSettings(){
  const busy=!online||pending||state.busy, setup=state.usb_setup, calibration=state.calibration;
  $('back-btn').disabled=!online||pending||!!setup||!!calibration;
  $('settings-init').disabled=busy||!!setup||!!calibration||!state.panel;
  $('usb-begin').disabled=busy||!!calibration;
  $('usb-idle').hidden=!!setup;$('usb-wizard').hidden=!setup;
  $('points-list').hidden=!!calibration;$('point-editor').hidden=!calibration;
  for(const button of document.querySelectorAll('[data-point]'))button.disabled=busy||!!setup||!state.initialized;
  for(const button of document.querySelectorAll('[data-axis],#point-save,#point-cancel'))button.disabled=busy||!calibration?.position;
  $('usb-next').disabled=busy;$('usb-cancel').disabled=busy;
  $('settings-message').textContent=state.error||state.message;
  $('settings-message').classList.toggle('error',!!state.error);
  if(settingsData){
    const c=settingsData.config;
    $('fixture-port').textContent=c.fixture_com_port;$('downloader-port').textContent=c.downloader_com_port;
    $('safe-z').textContent=c.safe_moving_Z;
    $('point-a-value').textContent=c.reference_point_A_steps.join(' / ')+' step';
    $('point-b-value').textContent=c.reference_point_B_steps.join(' / ')+' step';
    $('point-pcb-value').textContent=settingsData.first_pcb_position_steps?.join(' / ')+' step';
    if(!settingsData.first_pcb_position_steps)$('point-pcb-value').textContent='尚未保存 step 坐标，将根据毫米坐标定位';
    $('settings-model').textContent=settingsData.model||'未选择';
    if(!settingsData.model)$('point-pcb-value').textContent='请先在主界面选择型号';
  }
  if(setup){
    const steps={unplug:['1 / 3','请断开两个设备','现在不要连接工装和下载器。确认已断开后，点击下一步记录当前串口。'],fixture:['2 / 3','请连接工装','保持其它设备不变，只插入工装 USB，等待系统识别后点击下一步。'],downloader:['3 / 3','请连接下载器','保持工装连接，再插入下载器 USB，等待系统识别后点击下一步保存。']};
    const [step,title,description]=steps[setup.stage];
    $('usb-step').textContent=step;$('usb-title').textContent=title;$('usb-description').textContent=description;
    $('usb-detected').textContent=setup.fixture?'已识别工装：'+setup.fixture:'';
    $('usb-next').textContent=setup.stage==='downloader'?'识别并保存':'下一步';
  }
  if(calibration){
    $('editing-point').textContent=calibration.point==='PCB'?'第一块 PCB · '+calibration.model:calibration.point+' 校准点';
    ['x','y','z'].forEach((axis,i)=>$('position-'+axis).textContent=calibration.position?.[i]??'—');
  }
}
async function refreshSettings(){
  const response=await fetch('/api/settings',{headers:{'X-Settings-Token':settingsToken}});
  const data=await response.json();if(!response.ok)throw new Error(data.error);
  settingsData=data;render();
}
$('settings-init').addEventListener('click',()=>$('calibrate-dialog').showModal());
for(const step of ['begin','next','cancel'])$('usb-'+step).addEventListener('click',async()=>{
  const result=await action('/api/settings/usb',{action:step});
  if(result)try{await refreshSettings();}catch(error){toast(error.message);}
});
for(const button of document.querySelectorAll('[data-point]'))button.addEventListener('click',()=>{
  jogStep=10;renderJogMode();action('/api/settings/calibration/begin',{point:button.dataset.point});
});
function renderJogMode(){ $('jog-fine').classList.toggle('selected',jogStep===10);$('jog-coarse').classList.toggle('selected',jogStep===100); }
$('jog-fine').addEventListener('click',()=>{jogStep=10;renderJogMode();});
$('jog-coarse').addEventListener('click',()=>{jogStep=100;renderJogMode();});
for(const button of document.querySelectorAll('[data-axis]'))button.addEventListener('click',()=>action('/api/settings/calibration/jog',{axis:button.dataset.axis,delta:Number(button.dataset.direction)*jogStep}));
$('point-save').addEventListener('click',()=>{settingsDirty=true;action('/api/settings/calibration/finish',{save:true});});
$('point-cancel').addEventListener('click',()=>{settingsDirty=true;action('/api/settings/calibration/finish',{save:false});});
let settingsDirty=false;
async function poll(){
  try{
    if(!token||!online){const boot=await request('/api/bootstrap');token=boot.token;state=boot.state;models=boot.models;}
    else state=await request('/api/state');
    online=true;
  }catch(error){online=false;}
  if(settingsDirty&&!pending&&!state?.busy&&settingsToken){settingsDirty=false;try{await refreshSettings();}catch(error){toast(error.message);}}
  render();setTimeout(poll,250);
}
setInterval(()=>{$('clock').textContent=new Date().toLocaleString('zh-CN',{hour12:false});},1000);
poll();

async function refreshNetwork(){
  try{
    const response=await fetch('/api/network',{signal:AbortSignal.timeout(5000)});
    if(!response.ok)throw new Error('network');
    const data=await response.json();
    $('device-ip').textContent='设备 IP：'+(data.ips.length?data.ips.join(' / '):'未连接局域网');
  }catch(error){$('device-ip').textContent='设备 IP：获取失败';}
  setTimeout(refreshNetwork,10000);
}
refreshNetwork();

function renderEndurance(){
  const t=state.endurance, active=t?.status==='running';
  $('test-open').disabled=!online||pending||(state.busy&&!active)||!!state.calibration||!!state.usb_setup;
  $('test-start').disabled=!online||pending||state.busy||!state.initialized||!!state.calibration||!!state.usb_setup;
  $('test-cycles').disabled=state.busy;
  $('test-stop').disabled=!online||stopPending||!active||state.phase==='stopping';
  $('test-model').textContent=`当前型号：${state.model||'未选择'}`+(t?`　测试型号：${t.model}`:'');
  $('test-progress').textContent=t?`${{running:'测试中',complete:'测试完成',stopped:'测试已停止',error:'测试异常中止'}[t.status]} · 第 ${t.current} / ${t.cycles} 轮 · 已完成整板 ${t.finished} 轮 · PCB ${t.completed} / ${t.total}`:'尚未开始';
  $('test-bar').max=t?.total||1;$('test-bar').value=t?.completed||0;
  $('test-success').textContent=t?.success||0;$('test-failed').textContent=t?.failed||0;
  $('test-rate').textContent=t?.failure_rate==null?'—':t.failure_rate.toFixed(2)+'%';
  $('test-detail').textContent=t?`用时 ${elapsed(t.elapsed)} · ${state.error||((active||['complete','stopped'].includes(state.phase))?state.message:'测试结果已保留')}`:'';
}
$('test-open').addEventListener('click',()=>$('test-dialog').showModal());
$('test-start').addEventListener('click',()=>{
  if(!$('test-cycles').reportValidity())return;
  action('/api/settings/endurance',{cycles:Number($('test-cycles').value)});
});
$('test-stop').addEventListener('click',stopFixture);

let wifiKey='', touchTarget=null, touchShift=false;
function renderNetworkSettings(){
  const busy=!online||pending||state.busy||!!state.calibration||!!state.usb_setup;
  $('network-open').disabled=busy;
  $('wifi-scan').disabled=busy||state.wifi?.busy;
  $('wifi-connect').disabled=busy||state.wifi?.busy;
  $('report-save').disabled=busy;
  $('wifi-status').textContent=state.wifi?.message||'';
  const upload=state.upload;
  $('upload-status').textContent=upload?`${upload.message} · 待上传 ${upload.pending} 批`:'';
  $('footer-status').textContent=(state.work_order?`工单 ${state.work_order}`:'未指定工单 · 本次下载不上传')+(upload?` · 待补传 ${upload.pending} 批`:'');
  const networks=state.wifi?.networks||[], key=JSON.stringify(networks);
  if(key!==wifiKey){
    wifiKey=key;$('wifi-list').replaceChildren();
    for(const network of networks){
      const button=document.createElement('button');button.className='wifi-network';
      button.textContent=`${network.active?'✓ ':''}${network.ssid} · ${network.signal}% · ${network.security==='--'?'开放':network.security}`;
      button.addEventListener('click',()=>{$('wifi-ssid').value=network.ssid;$('wifi-hidden').checked=false;$('wifi-password').value='';});
      $('wifi-list').append(button);
    }
  }
}
$('network-open').addEventListener('click',async()=>{
  try{await refreshSettings();const c=settingsData.reporting;
    $('report-sn').value=c.fixture_sn;$('report-ip').value=c.server_ip;$('report-port').value=c.server_port;
    $('network-dialog').showModal();action('/api/settings/wifi',{action:'scan'});
  }catch(error){toast(error.message);}
});
$('wifi-scan').addEventListener('click',()=>action('/api/settings/wifi',{action:'scan'}));
$('wifi-connect').addEventListener('click',async()=>{
  const result=await action('/api/settings/wifi',{action:'connect',ssid:$('wifi-ssid').value,password:$('wifi-password').value,hidden:$('wifi-hidden').checked});
  if(result)$('wifi-password').value='';
});
$('wifi-show').addEventListener('change',()=>{$('wifi-password').type=$('wifi-show').checked?'text':'password';});
$('network-dialog').addEventListener('close',()=>{$('wifi-password').value='';$('wifi-show').checked=false;$('wifi-password').type='password';});
$('report-save').addEventListener('click',async()=>{
  const result=await action('/api/settings/reporting',{fixture_sn:$('report-sn').value,server_ip:$('report-ip').value.trim(),server_port:Number($('report-port').value)});
  if(result){toast('服务器配置已保存');await refreshSettings();}
});
function renderTouchKeys(){
  const rows=['1234567890', 'qwertyuiop','asdfghjkl','zxcvbnm', '-_./:@!#$%&*+=?,;()[]{}<>|~`^\\\"\''];
  $('touch-keys').replaceChildren();
  for(const row of rows){const line=document.createElement('div');line.className='touch-row';
    for(const key of row){const button=document.createElement('button');const value=touchShift?key.toUpperCase():key;
      button.textContent=value;button.addEventListener('click',()=>insertTouch(value));line.append(button);}
    $('touch-keys').append(line);
  }
  const line=document.createElement('div');line.className='touch-row';
  for(const [label,fn] of [['大小写',()=>{touchShift=!touchShift;renderTouchKeys();}],['空格',()=>insertTouch(' ')],['←',()=>moveTouch(-1)],['→',()=>moveTouch(1)],['退格',()=>insertTouch(null)],['清空',()=>{$('touch-input').value='';}]]){
    const button=document.createElement('button');button.textContent=label;button.addEventListener('click',fn);line.append(button);
  }
  $('touch-keys').append(line);
}
function moveTouch(delta){const input=$('touch-input'), pos=Math.max(0,Math.min(input.value.length,input.selectionStart+delta));input.focus();input.setSelectionRange(pos,pos);}
function insertTouch(text){const input=$('touch-input'),start=input.selectionStart,end=input.selectionEnd;
  const from=text===null&&start===end?Math.max(0,start-1):start;
  input.setRangeText(text===null?'':text,from,end,'end');input.focus();
}
for(const input of document.querySelectorAll('[data-touch]'))input.addEventListener('click',()=>{
  touchTarget=input;$('touch-title').textContent=input.parentElement.firstChild.textContent;
  $('touch-input').type=input.type==='password'?'password':'text';$('touch-input').value=input.value;
  renderTouchKeys();$('touch-dialog').showModal();$('touch-input').focus();
});
$('touch-done').addEventListener('click',()=>{if(touchTarget)touchTarget.value=$('touch-input').value;$('touch-dialog').close();});
$('touch-dialog').addEventListener('close',()=>{$('touch-input').value='';touchTarget=null;});

function renderWorkOrder(){
  const disabled=!online||pending||state.phase==='shutdown';
  for(const id of ['work-order-open','work-order-save','work-order-clear'])$(id).disabled=disabled;
  $('work-order-current').textContent=`工装 ${state.fixture_sn||'未配置 SN'} · 当前工单：${state.work_order||'未指定'}`;
  const alert=$('work-order-alert');
  if(!state.panel||state.work_order||state.work_order_alert_id==null){if(alert.open)alert.close();}
  else if(!$('main-page').hidden&&!document.querySelector('dialog[open]'))alert.showModal();
}
$('work-order-open').addEventListener('click',()=>{
  $('work-order-input').value=state.work_order||'';$('work-order-dialog').showModal();$('work-order-input').focus();
});
$('work-order-form').addEventListener('submit',async event=>{
  event.preventDefault();const work_order=$('work-order-input').value.trim().toUpperCase();
  if(!work_order){toast('请输入生产工单号，或使用清除按钮');return;}
  const result=await action('/api/settings/work-order',{work_order});
  if(result){$('work-order-dialog').close();toast('生产工单已指定：'+work_order);}
});
$('work-order-clear').addEventListener('click',async()=>{
  const result=await action('/api/settings/work-order',{work_order:''});
  if(result){$('work-order-dialog').close();toast('已清除工单，后续完整拼版不上传');}
});
async function dismissWorkOrder(){await action('/api/acknowledge-work-order',{alert_id:state.work_order_alert_id});}
$('dismiss-work-order').addEventListener('click',dismissWorkOrder);
$('work-order-alert').addEventListener('cancel',event=>{event.preventDefault();dismissWorkOrder();});
