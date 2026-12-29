(() => {
'use strict';
const dialog=document.querySelector('#report-dialog');let trigger;
document.querySelector('[data-open-report]')?.addEventListener('click',e=>{trigger=e.currentTarget;dialog.showModal();document.querySelector('#report-title').focus();});
document.querySelector('[data-close-report]')?.addEventListener('click',()=>dialog.close());
dialog?.addEventListener('close',()=>trigger?.focus());
const partnerDialog=document.querySelector('#partner-dialog');let partnerTrigger;
document.querySelectorAll('[data-open-partner]').forEach(btn=>btn.addEventListener('click',e=>{
  if(!partnerDialog)return;
  partnerTrigger=e.currentTarget;
  partnerDialog.showModal();
  partnerDialog.querySelector('#partner-title')?.focus();
}));
document.querySelector('[data-close-partner]')?.addEventListener('click',()=>partnerDialog?.close());
partnerDialog?.addEventListener('close',()=>partnerTrigger?.focus());
partnerDialog?.addEventListener('click',e=>{if(e.target===partnerDialog)partnerDialog.close();});
document.querySelector('[data-copy-partner-email]')?.addEventListener('click',async()=>{
  const copyStatus=document.querySelector('[data-partner-copy-status]');
  try{
    if(navigator.clipboard?.writeText){await navigator.clipboard.writeText('admin@teemobkk.io');if(copyStatus)copyStatus.textContent='복사되었습니다!';return;}
  }catch{}
  if(copyStatus)copyStatus.textContent='admin@teemobkk.io';
});
const partnerForm=document.querySelector('[data-partner-form]');
partnerForm?.addEventListener('submit',async e=>{
  e.preventDefault();
  const statusEl=partnerForm.querySelector('[data-partner-status]');
  const submitBtn=partnerForm.querySelector('button[type="submit"]');
  if(statusEl)statusEl.textContent='전송 중...';
  if(submitBtn)submitBtn.disabled=true;
  try{
    const resp=await fetch(partnerForm.action,{method:'POST',body:new FormData(partnerForm),headers:{'X-Requested-With':'XMLHttpRequest'}});
    const data=await resp.json().catch(()=>({}));
    if(resp.ok&&data.ok){
      partnerForm.reset();
      if(statusEl)statusEl.textContent='문의가 정상 접수되었습니다. 빠르게 회신드리겠습니다!';
    }else{
      if(statusEl)statusEl.textContent=data.error||'전송하지 못했습니다. admin@teemobkk.io로 보내주세요.';
    }
  }catch{
    if(statusEl)statusEl.textContent='네트워크 오류입니다. admin@teemobkk.io로 보내주세요.';
  }finally{
    if(submitBtn)submitBtn.disabled=false;
  }
});
document.querySelectorAll('form[data-confirm]').forEach(f=>f.addEventListener('submit',e=>{if(!confirm(f.dataset.confirm))e.preventDefault();}));
function removeFailedNewsImage(image){if(!(image instanceof HTMLImageElement)||!image.classList.contains('news-image'))return;const item=image.closest('.news-item');const thumbnail=image.closest('.news-thumbnail');image.remove();if(item?.classList.contains('has-video'))thumbnail?.classList.add('no-poster');else{thumbnail?.remove();item?.classList.remove('has-image');}}
function showFailedCommunityImage(image){if(!(image instanceof HTMLImageElement)||!image.classList.contains('community-post-image'))return;const media=image.closest('.community-post-media');if(!media||media.classList.contains('is-unavailable'))return;image.remove();media.classList.add('is-unavailable');const fallback=document.createElement('span');fallback.className='community-image-fallback';fallback.textContent='사진을 불러올 수 없습니다';media.append(fallback);}
document.addEventListener('error',e=>{removeFailedNewsImage(e.target);showFailedCommunityImage(e.target);},true);
document.querySelectorAll('img.news-image').forEach(image=>{if(image.complete&&image.naturalWidth===0)removeFailedNewsImage(image);});
document.querySelectorAll('img.community-post-image').forEach(image=>{if(image.complete&&image.naturalWidth===0)showFailedCommunityImage(image);});
const shareButton=document.querySelector('[data-share-article]');
shareButton?.addEventListener('click',async()=>{
const status=document.querySelector('[data-share-status]');
if(status)status.textContent='';
try{
if(typeof navigator.share==='function'){await navigator.share({title:shareButton.dataset.shareTitle||document.title,url:location.href});return;}
if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(location.href);if(status)status.textContent='기사 링크를 복사했습니다.';return;}
if(status)status.textContent='공유 기능을 사용할 수 없습니다. 주소 표시줄에서 링크를 복사해 주세요.';
}catch(error){if(error?.name!=='AbortError'&&status)status.textContent='공유하지 못했습니다. 주소 표시줄에서 링크를 복사해 주세요.';}
});
const scriptPrefix=(document.body.dataset.scriptPrefix||'').replace(/\/+$/,'');const listPage=[`${scriptPrefix}/`,`${scriptPrefix}/community/`,`${scriptPrefix}/newsroom/`].includes(location.pathname);const scrollKey='post-scroll:'+location.pathname+location.search;
function remember(){if(listPage)try{sessionStorage.setItem(scrollKey,String(scrollY));}catch{}}
window.addEventListener('pagehide',remember);document.addEventListener('click',e=>{if(e.target.closest('a[href]'))remember();});
window.addEventListener('pageshow',e=>{if(listPage&&!e.persisted)try{requestAnimationFrame(()=>scrollTo(0,Number(sessionStorage.getItem(scrollKey)||0)));}catch{}});
const user=document.body.dataset.userId,keyPrefix='post-draft:'+user+':';
try{const pending=sessionStorage.getItem('post-submitted:'+user);if(pending&&document.querySelector('[data-message-tags~="post-saved"]')){localStorage.removeItem(pending);sessionStorage.removeItem('post-submitted:'+user);}}catch{}
const form=document.querySelector('[data-editor]');if(!form)return;
const key=keyPrefix+form.dataset.draftKey,status=document.querySelector('#draft-status');let timer,dirty=false,submitting=false;
function read(){try{return JSON.parse(localStorage.getItem(key)||'null');}catch{return null;}}
const draftFields=['title','body','region','category','board_category','market_kind','market_price','market_region','market_status','job_kind','job_region','job_compensation','job_status','place_name','place_region','place_note','place_url','image_urls','board_data_version'];
let unversionedDraft=false;
  function save(){const data={};for(const name of draftFields)if(form.elements[name])data[name]=form.elements[name].value;if(unversionedDraft)data.board_data_version='';try{localStorage.setItem(key,JSON.stringify(data));status.textContent='텍스트와 사진 링크를 자동 저장했습니다. 선택한 사진 파일은 다시 선택해야 합니다.';return true;}catch{status.textContent='초안 자동 저장 실패. 내용을 복사한 뒤 브라우저 저장소 설정을 확인하세요.';return false;}}
const stored=read();if(stored&&!form.hasAttribute('data-bound')){if(['housing','banking'].includes(stored.category))stored.category='living';unversionedDraft=!!form.elements.board_data_version&&!(typeof stored.board_data_version==='string'&&stored.board_data_version);for(const name of draftFields){if(name==='category'&&form.dataset.selectedCategory)continue;if(form.elements[name]&&typeof stored[name]==='string')form.elements[name].value=stored[name];}status.textContent=unversionedDraft?'이전 초안의 기준 버전을 확인할 수 없습니다. 내용을 복사한 뒤 다른 브라우저에서 최신 게시글을 확인하고 다시 수정해 주세요.':'저장한 초안을 불러왔습니다. 서버에 등록하려면 아래 등록 버튼을 누르세요.';}
const categoryField=form.elements.category;
if(categoryField){
  const boardSections=[
    ['[data-market-fields]','market'],
    ['[data-job-fields]','jobs'],
    ['[data-place-fields]','foodtravel'],
    ['[data-notice-fields]','notice'],
  ];
  const syncBoardFields=()=>{
    for(const [selector,category] of boardSections){
      const section=form.querySelector(selector);
      if(!section)continue;
      const active=categoryField.value===category;
      section.hidden=!active;
      if('open' in section)section.open=active||section.querySelector('[aria-invalid="true"]')!==null;
      section.querySelectorAll('input,select,textarea').forEach(control=>{control.disabled=!active;});
    }
  };
  syncBoardFields();
  categoryField.addEventListener('change',syncBoardFields);
}
form.addEventListener('input',()=>{dirty=true;clearTimeout(timer);timer=setTimeout(save,300);});
form.addEventListener('change',()=>{dirty=true;save();});
if(stored&&!form.hasAttribute('data-bound'))form.dispatchEvent(new Event('draft:restored'));
form.addEventListener('submit',e=>{if(unversionedDraft){e.preventDefault();clearTimeout(timer);save();status.textContent='이전 초안의 기준 버전을 확인할 수 없습니다. 내용을 복사한 뒤 다른 브라우저에서 최신 게시글을 확인하고 다시 수정해 주세요.';return;}const original=form.dataset.originalCategory;if(['market','jobs','foodtravel'].includes(original)&&form.elements.category.value!==original&&!confirm('게시판을 변경하면 기존 게시판 정보가 삭제됩니다. 계속할까요?')){e.preventDefault();return;}clearTimeout(timer);save();for(const name of draftFields){const control=form.elements[name];if(control&&control.disabled){const hidden=document.createElement('input');hidden.type='hidden';hidden.name=name;hidden.value=control.value;form.appendChild(hidden);}}const snapshot=document.createElement('input');snapshot.type='hidden';snapshot.name='board_fields_snapshot';snapshot.value='1';form.appendChild(snapshot);submitting=true;try{sessionStorage.setItem('post-submitted:'+user,key);}catch{}});
document.addEventListener('click',e=>{const a=e.target.closest('a[href]');if(a&&dirty&&!e.ctrlKey&&!e.metaKey&&!e.shiftKey){if(!confirm('작성 화면을 나갈까요? 텍스트 초안은 이 브라우저에 보관합니다.')){e.preventDefault();return;}save();dirty=false;}});
window.addEventListener('beforeunload',e=>{if(dirty&&!submitting){save();e.preventDefault();e.returnValue='';}});
})();
