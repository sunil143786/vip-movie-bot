"use strict";
const $=id=>document.getElementById(id);
const modal=$("modal"),content=$("modal-content"),mstatus=$("modal-status");
let profile=null,mode="latest",offset=0,loading=false,version=0,seriesSelection=null;
let libraryBusy=false,catalogueRequest=null;
let featuredItems=[],featuredIndex=0,featuredGeneration=0,featuredRequest=null;
let ownerPrompt=new URLSearchParams(location.search).get("owner")==="1",ownerReady=!ownerPrompt;
let authMode=new URLSearchParams(location.search).get("auth")==="login"?"login":"register";
let noticesBusy=false,toastBusy=false;const toastQueue=[];
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
function btn(text,fn,cls="secondary"){const b=node("button",text,cls);b.type="button";b.addEventListener("click",fn);return b}
async function request(path,data,keepalive=false,signal=undefined){
 const resp=await fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify(data),cache:"no-store",keepalive,signal});
 let value;try{value=await resp.json()}catch{throw new Error(await resp.text().catch(()=> "Request failed.")||"Request failed.")}
 if(!resp.ok){const err=new Error(value.error||"Request failed.");err.code=value.code;err.status=resp.status;throw err}
 return value
}
const api=(data,keepalive=false,signal=undefined)=>request("/cinema/api",data,keepalive,signal);
function applyProfile(p){
 const first=!profile||profile.username!==p.username;
 profile=p;$("login").hidden=true;$("session-loading").hidden=true;$("app").hidden=false;$("vip").hidden=p.free_mode;$("account").hidden=false;
 $("greeting").textContent="WELCOME, "+p.username.toUpperCase();$("quota").textContent=p.free_mode?"Unlimited free access":p.vip?"Unlimited file access":p.remaining+" / "+p.limit+" files left today";
 $("meter-fill").style.width=(p.vip||p.free_mode?100:p.remaining/p.limit*100)+"%";$("vip").textContent=p.vip?"◆ VIP ACTIVE":"◆ GET VIP";
 $("verify").hidden=p.free_mode;$("verify").textContent=p.verified?"✓ ACCESS VERIFIED":"♻ VERIFY FREE ACCESS";
 $("owner-code").value="";$("owner-login").open=false;
 const stats=p.owner_stats;$("owner-stats").hidden=!stats;$("owner-badge").hidden=!stats;$("owner-dashboard").hidden=!stats;
 if(first){
  // Let the initial latest catalogue request start before optional background work.
  const user=p.username;setTimeout(()=>{if(profile?.username!==user)return;refreshLibraryCount();refreshFeatured();refreshSupportUnread();syncPush().catch(()=>{});if(p.owner_stats_deferred)refreshProfile().catch(()=>{});else checkNotices()},400);
 }
 $("member-count").textContent=stats?.registered!=null?Number(stats.registered).toLocaleString():"—";$("login-count").textContent=stats?.signed_in!=null?Number(stats.signed_in).toLocaleString():"—";$("online-count").textContent=stats?.online!=null?Number(stats.online).toLocaleString():"—";
}
function signout(){resetFeatured();seriesSelection=null;$("series-filters").hidden=true;$("support-unread").hidden=true;$("support-chat").setAttribute("aria-label","Live Chat");pushGeneration++;pushEnabled=false;updatePushButton();if(catalogueRequest)catalogueRequest.abort();version++;loading=false;profile=null;$("library-total").textContent="—";$("library-live-status").textContent="SYNCING";$("library-live-status").classList.remove("live-ready");mode="latest";$("query").value="";$("heading").textContent="Latest uploads";document.querySelectorAll("[data-mode]").forEach(b=>b.classList.toggle("active",b.dataset.mode==="latest"));$("results").replaceChildren();toastQueue.length=0;$("toast").hidden=true;$('owner-stats').hidden=true;$('owner-badge').hidden=true;$('owner-dashboard').hidden=true;for(const id of ['member-count','login-count','online-count'])$(id).textContent='—';$("app").hidden=true;$("vip").hidden=true;$("account").hidden=true;$("session-loading").hidden=true;$("login").hidden=false;$("password").value="";setPasswordVisible(false);$("owner-code").value="";$("owner-status").textContent="";if(modal.open)modal.close()}
function showFeatured(){
 const item=featuredItems[featuredIndex];
 $("hero-controls").hidden=featuredItems.length<2;
 if(!item){
  $("hero-title").replaceChildren(document.createTextNode("Unlimited "),node("em","Entertainment."));
  $("hero-caption").textContent="Movies, series & music. No Telegram required.";
  $("browse-movies").textContent="▶ Explore Movies";
  return;
 }
 $("hero-title").textContent=item.name;
 $("hero-caption").textContent="Trending this week • "+size(item.size)+" • No Telegram required";
 $("browse-movies").textContent="▶ View Movie";
 $("hero-position").textContent=(featuredIndex+1)+" / "+featuredItems.length;
}
function resetFeatured(){
 featuredGeneration++;if(featuredRequest)featuredRequest.abort();featuredRequest=null;featuredItems=[];featuredIndex=0;showFeatured();
}
async function refreshFeatured(){
 if(!profile)return;
 if(featuredRequest)featuredRequest.abort();
 const controller=new AbortController();featuredRequest=controller;
 const generation=++featuredGeneration;
 try{
  const r=await api({action:"catalogue",q:"",mode:"trending",offset:0},false,controller.signal);
  if(generation!==featuredGeneration||!profile)return;
  const oldId=featuredItems[featuredIndex]?.id;
  featuredItems=(Array.isArray(r.items)?r.items:[]).filter(i=>i&&typeof i.id==="string"&&typeof i.name==="string").slice(0,5);
  featuredIndex=Math.max(0,featuredItems.findIndex(i=>i.id===oldId));showFeatured();
 }catch(e){if(generation===featuredGeneration&&e.name!=="AbortError"&&!featuredItems.length)showFeatured()}
 finally{if(featuredRequest===controller)featuredRequest=null}
}
function stepFeatured(delta){if(featuredItems.length){featuredIndex=(featuredIndex+delta+featuredItems.length)%featuredItems.length;showFeatured()}}
$("hero-prev").addEventListener("click",()=>stepFeatured(-1));
$("hero-next").addEventListener("click",()=>stepFeatured(1));
async function refreshLibraryCount(){
 if(!profile||libraryBusy||document.hidden)return;
 libraryBusy=true;const user=profile.username;
 try{const r=await api({action:"library_count"});if(profile?.username!==user)return;
 if(!Number.isSafeInteger(r.files)||r.files<0)throw new Error("Count unavailable");
 $("library-total").textContent=r.files.toLocaleString("en-IN");$("library-live-status").textContent="LIVE";$("library-live-status").classList.add("live-ready")
 }catch{if(profile?.username===user){$("library-live-status").textContent="OFFLINE";$("library-live-status").classList.remove("live-ready")}}
 finally{libraryBusy=false}
}
async function refreshProfile(initial=false){try{applyProfile(await api({action:"profile",initial}));if(!initial)checkNotices();return true}catch(e){if(e.status===401){signout();return false}throw e}}
function toast(title,description,success=true){
 toastQueue.push({title,description,success});nextToast()
}
function nextToast(){
 if(toastBusy||!toastQueue.length)return;toastBusy=true;
 const t=toastQueue.shift(),box=$("toast");
 box.classList.toggle("warning",!t.success);$("toast-icon").textContent=t.success?"✓":"!";
 $("toast-title").textContent=t.title;$("toast-description").textContent=t.description;
 (modal.open?modal:document.body).append(box);box.hidden=false;
 setTimeout(()=>{box.hidden=true;toastBusy=false;nextToast()},2800)
}
async function checkNotices(){
 if(!profile||noticesBusy||document.hidden)return;noticesBusy=true;const username=profile.username;
 try{
  const r=await api({action:"notices"});
  if(!r.items.length||profile?.username!==username)return;
  if(!await refreshProfile()||profile?.username!==username)return;
  for(const n of r.items){
   if(n.kind==="verification")toast("Verification complete","Valid for "+n.duration+" hours");
   if(n.kind==="grant"&&profile?.vip)toast("VIP activated",n.duration+" days added by Owner");
   if(n.kind==="vip_removed"&&!profile?.vip)toast("Website VIP removed","Your account is now on regular access.",false);
   if(n.kind==="payment"){
    if(modal.open&&$("modal-title").textContent==="BharatPe payment")modal.close();
    toast("Payment complete",(profile?.vip?"VIP active • ":"")+n.duration+" days added")
   }
  }
 }catch{}finally{noticesBusy=false}
}
function setPasswordVisible(visible){
 $("password").type=visible?"text":"password";
 $("password-toggle").textContent=visible?"HIDE":"SHOW";
 $("password-toggle").setAttribute("aria-label",visible?"Hide password":"Show password");
 $("password-toggle").setAttribute("aria-pressed",String(visible));
}
$("password-toggle").addEventListener("click",()=>setPasswordVisible($("password").type==="password"));
function setAuthMode(next,clear=false){
 setPasswordVisible(false);
 authMode=next;const signup=next==="register";
 $("login-title").replaceChildren(document.createTextNode(signup?"Create New ":"Welcome "),node("em",signup?"Account.":"Back."));
 $("login-description").textContent=signup?"नए member यहाँ अपना free account बनाएँ। Telegram is not required.":"पहले से account है? अपना username और password डालकर Login करें।";
 $("register").textContent=signup?"Already have an account? LOGIN →":"New here? CREATE NEW ACCOUNT →";
 $("signin").textContent=signup?"CREATE NEW ACCOUNT →":"LOGIN →";
 $("username-label").textContent=signup?"Choose Username":"Username";
 $("password-label").textContent=signup?"Create Password":"Password";
 $("username").placeholder=signup?"e.g. rahul_2026":"Your username";
 $("password").placeholder=signup?"Choose a password":"Your password";
 $("password").autocomplete=signup?"new-password":"current-password";
 $("username-help").hidden=!signup;$("password-help").hidden=!signup;
 if(clear){$("password").value="";$("auth-status").textContent=""}
}
async function auth(action){
 if(ownerPrompt)return;
 const name=$("username").value,pass=$("password").value;
 if(!$("auth").reportValidity())return;setPasswordVisible(false);
 $("signin").disabled=$("register").disabled=true;$("auth-status").textContent="Please wait…";
 try{await request("/cinema/auth",{action,username:name,password:pass});$("password").value="";$("auth-status").textContent="";await refreshProfile(true);load()}
 catch(e){$("auth-status").textContent=action==="register"&&e.status===409?"Username unavailable. Choose another, or tap Login if you already have an account.":action==="login"&&e.status===401?"Incorrect username or password. New member? Tap Create New Account.":e.message}finally{$("signin").disabled=$("register").disabled=false}
}
$("auth").addEventListener("submit",e=>{e.preventDefault();auth(authMode)});$("register").addEventListener("click",()=>setAuthMode(authMode==="register"?"login":"register",true));
if(!ownerPrompt)setAuthMode(authMode);
$("owner-auth").addEventListener("submit",async e=>{
 e.preventDefault();if(!ownerReady)return;const code=$("owner-code").value;if(!code)return;
 $("owner-submit").disabled=$("signin").disabled=$("register").disabled=true;$("owner-status").textContent="Checking owner code…";
 try{await request("/cinema/auth",{action:"owner",code});$("owner-code").value="";$("owner-status").textContent="";if(await refreshProfile(true)){if(ownerPrompt){ownerPrompt=false;history.replaceState(null,"","/cinema");$("auth").hidden=false;$("member-login").hidden=true;$("login-kicker").textContent="YOUR CINEMA ACCOUNT";setAuthMode("login",true)}load()}}
 catch(e){$("owner-status").textContent=e.message}
 finally{$("owner-submit").disabled=$("signin").disabled=$("register").disabled=false}
});
function showModal(title){modal.classList.toggle("vip-ticket-modal",title==="VIP Membership");modal.classList.toggle("vip-payment-modal",title==="BharatPe payment");$("modal-title").textContent=title;stopVideo();content.replaceChildren();mstatus.textContent="";if(!modal.open)modal.showModal()}
$("close").addEventListener("click",()=>modal.close());
function size(n){return n>=1073741824?(n/1073741824).toFixed(2)+" GB":(n/1048576).toFixed(1)+" MB"}
function stopVideo(){for(const v of content.querySelectorAll("video")){v._saveProgress?.();v.pause();v.removeAttribute("src");v.load()}}
modal.addEventListener("close",stopVideo);
function resumeable(item){return item.position>0&&item.position<item.duration-Math.max(1,Math.min(30,Math.floor(item.duration/20)))}
function timeLabel(seconds){const s=Math.floor(seconds);return Math.floor(s/3600)+":"+String(Math.floor(s/60)%60).padStart(2,"0")+":"+String(s%60).padStart(2,"0")}
function trackVideo(video,item,grant){
 const username=profile.username, token=grant.stream_url.split("/").pop();let lastSent=-1,lastAt=0,ready=false;
 const save=()=>{
  if(!ready||profile?.username!==username||!Number.isFinite(video.duration)||video.duration<1||video.duration>604800)return;
  const duration=Math.round(video.duration),position=Math.min(duration,Math.max(0,Math.round(video.currentTime)));
  if(position===lastSent)return;lastSent=position;lastAt=Date.now();item.position=position;item.duration=duration;
  api({action:"progress",token,position,duration},true).catch(()=>{if(lastSent===position)lastSent=-1})
 };
 video._saveProgress=save;
 video.addEventListener("loadedmetadata",()=>{if(resumeable(item)&&item.position<video.duration)video.currentTime=item.position;ready=true});
 video.addEventListener("timeupdate",()=>{if(Date.now()-lastAt>=15000&&video.currentTime>0)save()});
 for(const event of ["pause","ended","seeked"])video.addEventListener(event,save);
}
function card(item){
 const row=node("article",undefined,"card"),icon=node("div","▸","tile"),box=node("div",undefined,"item");icon.setAttribute("aria-hidden","true");const title=node("h3",item.name);const titleButton=btn(item.name,()=>chooseVersions(item),"media-title-link");title.replaceChildren(titleButton);box.append(title,node("p",size(item.size)+" • "+(item.quality||"Media file")));
 if(Number.isInteger(item.season))box.prepend(node("span",(item.season>0?"Season "+item.season:"Episodes")+(Number.isInteger(item.episode)?" • Episode "+item.episode:""),"series-card-tag"));
 if(typeof item.thumbnail==="string"&&/^\/cinema\/thumbnail\/[1-9][0-9]{0,18}$/.test(item.thumbnail)){
  const img=node("img");img.alt="";img.loading="lazy";img.decoding="async";img.style.opacity="0";
  img.addEventListener("load",()=>{img.style.opacity="1"},{once:true});
  img.addEventListener("error",()=>img.remove(),{once:true});img.src=item.thumbnail;icon.append(img);
 }
 if(resumeable(item)){box.append(node("p","Resume at "+timeLabel(item.position),"resume-label"));const bar=node("div",undefined,"resume-meter"),fill=node("span");fill.style.width=Math.min(100,item.position/item.duration*100)+"%";bar.append(fill);box.append(bar)}
 if(mode==="history"&&item.last_download)box.append(node("p","Requested "+new Date(item.last_download*1000).toLocaleString(),"resume-label"));
 const watchLabel=()=>resumeable(item)?"▶ CONTINUE":"▶ WATCH ONLINE";
 const controls=node("div",undefined,"file-actions");let grant=null;
 async function open(watch){
  play.disabled=get.disabled=true;const pressed=watch?play:get;pressed.textContent="PREPARING…";
  try{
   if(!grant||grant.expires<=Date.now()/1000+5){grant=await api({action:"download",id:item.id});if(!/^\/webdownload\/[A-Za-z0-9_-]{43}$/.test(grant.url)||!/^\/webmedia\/[A-Za-z0-9_-]{43}$/.test(grant.stream_url))throw new Error("Invalid media link.");refreshProfile().catch(()=>{})}
   if(watch){
    showModal(item.name);const video=node("video",undefined,"player");video.controls=true;video.playsInline=true;video.preload="metadata";trackVideo(video,item,grant);video.src=grant.stream_url;
    const download=node("a","DOWNLOAD FILE ↓","primary media-download");download.href=grant.url;download.download="";
    const buffer=node("p","", "playback-status");buffer.setAttribute("role","status");
    for(const event of ["waiting","seeking","stalled"])video.addEventListener(event,()=>{buffer.textContent="Buffering…"});
    for(const event of ["playing","canplay","seeked"])video.addEventListener(event,()=>{buffer.textContent=""});
    video.addEventListener("error",()=>{buffer.textContent="Browser codec unsupported. Try MX Player, VLC or PLAYit."});
    const players=node("div",undefined,"external-players");
    const back=btn("← BACK",()=>modal.close(),"secondary media-back");
    const upNext=node("div",undefined,"up-next");upNext.hidden=true;
    content.append(video,buffer,upNext,players,download,back,node("p","External apps use their own playback controls. Continue Watching on the website only saves browser playback.","note"));
    externalPlayers(players,grant,video);if(Number.isInteger(item.episode))showNextEpisode(upNext,item,video);
   }else{const link=node("a");link.href=grant.url;link.download="";document.body.append(link);link.click();link.remove()}
  }catch(e){grant=null;$("status").textContent=e.message;if(modal.open)mstatus.textContent=e.message;if(e.code==="verify")verify();else if(e.code==="limit")plans()}
  finally{play.textContent=watchLabel();get.textContent="↓ DOWNLOAD";play.disabled=get.disabled=false}
 }
 const play=btn(watchLabel(),()=>open(true),"watch"),get=btn("↓ DOWNLOAD",()=>open(false),"get");controls.append(play,get);
 controls.append(btn("QUALITY / LANGUAGE",()=>chooseVersions(item),"secondary version-choice"));
 if(Number.isInteger(item.episode))controls.append(btn("↓ ALL EPISODES",()=>chooseSeason(item),"secondary version-choice"));
 row.append(icon,box,controls);row._openWatch=()=>open(true);row._openDownload=()=>open(false);return row
}
function qualityName(value){return value==="2160p"?"4K / 2160p":value||"Original file"}
function languageName(item){return item.languages?.length?item.languages.join(" • "):"Language not specified"}
function filterControl(label,values,onChange){
 const wrap=node("label",undefined,"version-filter"),name=node("span",label),select=node("select");
 for(const [value,text] of values){const option=node("option",text);option.value=value;select.append(option)}
 select.addEventListener("change",onChange);wrap.append(name,select);return {wrap,select}
}
function languageOptions(items){return [["","All languages"],...Array.from(new Set(items.flatMap(i=>i.languages||[]))).sort().map(l=>[l,l]),...(items.some(i=>!i.languages?.length)?[["unknown","Not specified"]]:[])]}
function matchesLanguage(item,lang){return !lang||(lang==="unknown"?!item.languages?.length:item.languages?.includes(lang))}
function versionHeader(item,title){
 const box=node("div",undefined,"version-header");
 if(typeof item.thumbnail==="string"&&/^\/cinema\/thumbnail\/[1-9][0-9]{0,18}$/.test(item.thumbnail)){
  const image=node("img");image.alt="";image.src=item.thumbnail;image.addEventListener("error",()=>image.remove(),{once:true});box.append(image)
 }
 box.append(node("strong",title));return box
}
async function chooseVersions(item){
 showModal("Choose quality");const panel=node("div",undefined,"version-panel");content.append(panel);panel.append(node("p","Finding available versions…","note"));
 const user=profile?.username;const current=()=>modal.open&&panel.isConnected&&profile?.username===user;
 try{
  const data=await api({action:"media_variants",id:item.id});if(!current())return;
  panel.replaceChildren(versionHeader(item,data.title||item.name));
  const items=data.items||[],list=node("div",undefined,"version-list");
  const render=()=>{list.replaceChildren();const shown=items.filter(x=>matchesLanguage(x,language.select.value));
   if(!shown.length)list.append(node("p","No files match this language.","note"));
   for(const version of shown){
    const row=node("div",undefined,"version-row");row.append(node("strong",qualityName(version.quality)+" • "+size(version.size)),node("p",languageName(version),"note"),node("p",version.name,"version-filename"));
    const target=card(version),actions=node("div",undefined,"version-actions");
    const download=btn("↓ DOWNLOAD",async()=>{download.disabled=true;try{await target._openDownload()}finally{download.disabled=false}},"primary");
    const watch=btn("▶ WATCH ONLINE",async()=>{watch.disabled=true;try{await target._openWatch()}finally{watch.disabled=false}},"secondary");
    actions.append(download,watch);row.append(actions);list.append(row)
   }
  };
  const language=filterControl("Language",languageOptions(items),render);panel.append(language.wrap,list);
  if(data.truncated)panel.append(node("p","Many matching files. Use a more specific title for additional versions.","note"));
  panel.append(btn("← BACK",()=>modal.close(),"secondary media-back"));render()
 }catch(e){if(current())panel.replaceChildren(node("p",e.message,"note"),btn("← BACK",()=>modal.close(),"secondary media-back"))}
}
async function chooseSeason(item){
 showModal("Download all episodes");const panel=node("div",undefined,"version-panel");content.append(panel);panel.append(node("p","Finding episodes in this season…","note"));
 const user=profile?.username,current=()=>modal.open&&panel.isConnected&&profile?.username===user;
 try{
  const data=await api({action:"season_files",id:item.id});if(!current())return;
  const items=(data.items||[]).filter(i=>Number.isInteger(i.episode)),allEpisodes=new Set(items.map(i=>i.episode));
  const heading=data.season>0?"Season "+data.season:"Episodes";panel.replaceChildren(versionHeader(item,(data.title||"Series")+" • "+heading));
  const filters=node("div",undefined,"version-filter-grid"),list=node("div",undefined,"version-list"),summary=node("p",undefined,"season-summary"),ready=new Map(),selection=new Map();
  let busy=false;
  const qualityOptions=[["","All qualities"],...Array.from(new Set(items.map(i=>i.quality).filter(Boolean))).sort((a,b)=>parseInt(a)-parseInt(b)).map(q=>[q,qualityName(q)])];
  if(items.some(i=>!i.quality))qualityOptions.push(["unknown","Not specified"]);
  const quality=filterControl("Quality",qualityOptions,render),language=filterControl("Language",languageOptions(items),render);
  const check=btn("Select all",()=>{const chosen=Array.from(selection.values());const selectAll=chosen.some(x=>!x.check.checked);chosen.forEach(x=>x.check.checked=selectAll);updateSummary()},"secondary");
  const batch=btn("↓ DOWNLOAD ALL SELECTED",launch,"primary");
  function updateSummary(){
   const choices=Array.from(selection.values()).filter(x=>x.check.checked&&x.item);const total=choices.reduce((n,x)=>n+Number(x.item.size||0),0);
   const pending=choices.filter(x=>!ready.has(x.item.id)).length;summary.textContent=choices.length+" selected • "+size(total)+(pending!==choices.length?" • "+(choices.length-pending)+" links prepared":"");
   batch.disabled=busy||pending===0;check.disabled=busy;quality.select.disabled=language.select.disabled=busy;for(const entry of selection.values()){entry.check.disabled=busy;entry.select.disabled=busy}
  }
  function drawReady(entry){
   entry.link.replaceChildren();const grant=ready.get(entry.item.id);
   if(grant){const link=node("a","↓ DOWNLOAD AGAIN / OPEN LINK","secondary season-ready");link.href=grant.url;link.download="";entry.link.append(link)}
  }
  function render(){
   if(busy)return;list.replaceChildren();selection.clear();
   const groups=new Map(),q=quality.select.value,l=language.select.value;
   for(const f of items){if(q&&(q==="unknown"?!!f.quality:f.quality!==q)||!matchesLanguage(f,l))continue;if(!groups.has(f.episode))groups.set(f.episode,[]);groups.get(f.episode).push(f)}
   for(const [episode,versions] of [...groups].sort((a,b)=>a[0]-b[0])){
    const row=node("div",undefined,"version-row"),label=node("label",undefined,"episode-check"),checkBox=node("input");checkBox.type="checkbox";checkBox.checked=true;
    label.append(checkBox,node("strong","Episode "+episode));row.append(label);
    const select=node("select");select.setAttribute("aria-label","Choose version for episode "+episode);
    for(const v of versions){const option=node("option",qualityName(v.quality)+" • "+languageName(v)+" • "+size(v.size));option.value=v.id;select.append(option)}
    const preferred=versions.find(v=>v.quality===item.quality&&JSON.stringify(v.languages)===JSON.stringify(item.languages))||versions.find(v=>v.quality===item.quality)||versions[0];select.value=preferred.id;
    const fileName=node("p",preferred.name,"version-filename"),link=node("div");const entry={item:preferred,check:checkBox,select,link};
    selection.set(episode,entry);select.addEventListener("change",()=>{entry.item=versions.find(v=>v.id===select.value);fileName.textContent=entry.item.name;drawReady(entry);updateSummary()});checkBox.addEventListener("change",updateSummary);row.append(select,fileName,link);list.append(row);drawReady(entry)
   }
   if(!groups.size)list.append(node("p","No episodes match these filters.","note"));
   if(groups.size<allEpisodes.size)list.prepend(node("p",(allEpisodes.size-groups.size)+" available episodes do not have matching versions for these filters.","note"));
   updateSummary()
  }
  async function launch(){
   if(busy||!current())return;
   // Browser controls actual transfer completion; limit simultaneous launch bursts.
   const pending=Array.from(selection.values()).filter(x=>x.check.checked&&!ready.has(x.item.id));
   const batchItems=pending.slice(0,5);if(!batchItems.length)return;
   busy=true;updateSummary();let count=0;
   try{
    for(const entry of batchItems){
     if(!current())break;
     const grant=await api({action:"download",id:entry.item.id});
     if(!/^\/webdownload\/[A-Za-z0-9_-]{43}$/.test(grant.url))throw new Error("Invalid download link.");
     if(!current())break;ready.set(entry.item.id,grant);drawReady(entry);
     const link=entry.link.querySelector("a");link?.click();count++;mstatus.textContent=count+" download requests sent. Check your browser downloads.";
     await new Promise(resolve=>setTimeout(resolve,1000))
    }
    if(current())mstatus.textContent=count+" download requests sent. "+(pending.length>count?"Tap Download all selected again for the next files. ":"")+"If a download was blocked, tap its prepared link.";
   }catch(e){if(current()){mstatus.textContent=e.message+" "+count+" requests sent.";if(e.code==="verify")mstatus.append(btn("VERIFY ACCESS",verify,"secondary"),btn("GET VIP",plans,"secondary"));else if(e.code==="limit")mstatus.append(btn("GET VIP",plans,"secondary"))}}
   finally{busy=false;if(current()){updateSummary();refreshProfile().catch(()=>{})}}
  }
  filters.append(quality.wrap,language.wrap);panel.append(filters,check,summary,batch,node("p","Downloads start in batches of up to 5 to reduce overload. Each file uses your normal allowance. Allow multiple downloads if prompted.","note"),list);
  if(data.truncated)panel.append(node("p","Some matching files were omitted because the season is unusually large.","note"));
  panel.append(btn("← BACK",()=>modal.close(),"secondary media-back"));render()
 }catch(e){if(current())panel.replaceChildren(node("p",e.message,"note"),btn("← BACK",()=>modal.close(),"secondary media-back"))}
}

async function showNextEpisode(panel,item,video){
 const user=profile?.username;
 try{
  const r=await api({action:"next_episode",id:item.id});
  if(!panel.isConnected||!modal.open||profile?.username!==user||!r.item)return;
  const next=r.item,head=node("strong","UP NEXT","series-card-tag"),label=node("p","Episode "+next.episode+(next.season>0?" • Season "+next.season:""),"next-episode-label");
  const preview=node("div",undefined,"next-episode-preview");
  if(typeof next.thumbnail==="string"&&/^\/cinema\/thumbnail\/[1-9][0-9]{0,18}$/.test(next.thumbnail)){const img=node("img");img.src=next.thumbnail;img.alt="";img.loading="lazy";img.addEventListener("error",()=>img.remove(),{once:true});preview.append(img)}
  preview.append(label);const button=btn("NEXT EPISODE →",async()=>{button.disabled=true;video._saveProgress?.();video.pause();try{await card(next)._openWatch()}finally{button.disabled=false}},"primary");
  panel.append(head,preview,button);panel.hidden=false;
 }catch{}
}
function renderSeriesFilters(groups,selected){
 const box=$("series-filters");box.replaceChildren();
 if(!Array.isArray(groups)||!groups.length){box.hidden=true;return}
 const count=groups.reduce((sum,x)=>sum+Number(x.files||0),0);
 box.append(node("p",count.toLocaleString("en-IN")+" matching files • choose a season","series-count"));
 const tabs=node("div",undefined,"series-tabs");
 for(const [id,label] of [[-1,"All seasons"],...groups.map(x=>[x.season,(x.season===-2?"Other files":x.season===0?"Episodes":"Season "+x.season)+" · "+(x.episodes>0?x.episodes+" ep":x.files+" files")])]){
  const button=btn(label,()=>{seriesSelection=id;load(true,true)},"secondary series-tab"+(id===selected?" active":""));button.setAttribute("aria-pressed",String(id===selected));tabs.append(button)
 }
 box.append(tabs);box.hidden=false
}
async function load(reset=true,keepSeason=false){
 if(!profile||(!reset&&loading))return;if(catalogueRequest)catalogueRequest.abort();catalogueRequest=new AbortController();const signal=catalogueRequest.signal;loading=true;const v=++version;if(reset){offset=0;$("results").replaceChildren();if(!keepSeason){seriesSelection=null;$("series-filters").hidden=true}};$("more").hidden=true;$("status").textContent="Loading…";
 try{const r=await api({action:"catalogue",q:$("query").value.trim(),mode,offset,...(seriesSelection!==null?{series_season:seriesSelection}:{})},false,signal);if(v!==version)return;if(Number.isInteger(r.series_season)){seriesSelection=r.series_season;if(Array.isArray(r.seasons))renderSeriesFilters(r.seasons,seriesSelection)}else if(reset){seriesSelection=null;$("series-filters").hidden=true}const frag=document.createDocumentFragment();r.items.forEach(i=>frag.append(card(i)));$("results").append(frag);offset+=r.items.length;$("more").hidden=!r.more;$("status").textContent=$("results").children.length?"":({continue:"No unfinished videos yet.",history:"No download requests yet."}[mode]||"No matching files found.");
  if(typeof r.corrected_query==="string"&&r.corrected_query.length<=100&&r.items.length){
   $("query").value=r.corrected_query;$("status").textContent="Showing results for "+r.corrected_query;
  }else if(!r.items.length&&Array.isArray(r.suggestions)&&r.suggestions.length){
   $("status").textContent="Did you mean? ";const choices=node("span",undefined,"smart-search-choices");
   for(const word of r.suggestions.slice(0,3)){if(typeof word!=="string"||word.length>100)continue;choices.append(btn(word,()=>{$("query").value=word;load()},"secondary smart-search-choice"))}
   $("status").append(choices);
  }}
 catch(e){if(v===version&&e.name!=="AbortError")$("status").textContent=e.message}finally{if(v===version)loading=false}
}
async function verify(){
 showModal("Free verification");content.append(node("p","Complete one verification to unlock free streaming and downloads. VIP members skip this step.","note"));const start=btn("START VERIFICATION →",async()=>{
  start.disabled=true;try{const r=await api({action:"verify"});if(r.ok){await refreshProfile();mstatus.textContent="Access is verified.";return}const u=new URL(r.url);if(u.protocol!=="https:"||!["softurl.in","www.softurl.in"].includes(u.hostname))throw new Error("Invalid verification link.");window.location.assign(u.href)}catch(e){mstatus.textContent=e.message}finally{start.disabled=false}
 },"secondary");const choices=node("div",undefined,"account-tools");choices.append(start,btn("▶ HOW TO VERIFY",()=>{if(content.querySelector(".verify-guide"))return;const guide=node("section",undefined,"verify-guide"),video=node("video");video.src="/cinema/verification-guide.mp4";video.controls=true;video.playsInline=true;video.preload="metadata";video.style.cssText="display:block;width:100%;max-height:60vh;background:#101827;border-radius:12px";guide.append(node("h3","How to Verify"),node("p","Video mein dikhaye gaye steps follow karein. Website par verification ke baad apne account mein wapas aayein.","note"),video);content.append(guide);guide.scrollIntoView({block:"nearest"})},"secondary"),btn("◆ GET VIP — SKIP VERIFICATION",plans,"primary"));content.append(choices)
}
async function quote(plan,isCurrent=()=>true){
 try{
  const r=await api({action:"quote",plan});if(!isCurrent())return;showModal("BharatPe payment");
  const view=node("div",undefined,"ticket-pay-view"),ticket=node("div",undefined,"payment-ticket"),duration=node("div",undefined,"payment-duration");
  duration.append(node("strong",r.days+" Day"),node("span","VIP Plan"));ticket.append(duration,node("strong","₹"+r.price,"payment-amount"));
  const pic=node("img",undefined,"qr"),qrbox=node("div",undefined,"payment-qr");pic.alt="Merchant payment QR";qrbox.append(pic);
  const steps=node("ol",undefined,"payment-steps");for(const step of ["Check recipient and pay exactly ₹"+r.price,"Enter the actual 12-digit UTR / RRN","Wait for admin approval"]){steps.append(node("li",step))}
  const form=node("form",undefined,"payform"),label=node("label","Payment UTR / RRN"),input=node("input");
  input.inputMode="numeric";input.pattern="[0-9]{12}";input.maxLength=12;input.required=true;input.placeholder="Enter 12-digit UTR";label.append(input);
  const submit=node("button","SUBMIT FOR APPROVAL","primary");submit.type="submit";submit.disabled=true;
  const support=btn("☏ PAYMENT SUPPORT",()=>{if(input.value.trim()&&!window.confirm("Open Support? Your unsubmitted UTR will not be saved."))return;profile?.owner_stats?supportInbox():supportChat()},"secondary payment-support");
  pic.addEventListener("load",()=>submit.disabled=false);pic.addEventListener("error",()=>mstatus.textContent="QR could not load. Do not pay.");
  form.append(label,submit);
  form.addEventListener("submit",async e=>{e.preventDefault();submit.disabled=true;support.disabled=true;try{const r=await api({action:"receipt",utr:input.value.trim()});if(!view.isConnected)return;mstatus.textContent="Receipt #"+r.id+" submitted. Wait for admin approval.";input.value="";form.remove()}catch(err){if(view.isConnected){mstatus.textContent=err.message;submit.disabled=false}}finally{support.disabled=false}});
  view.append(ticket,qrbox,steps,form,support,node("p","Never share your UPI PIN, OTP or card information.","payment-warning"));content.append(view);pic.src=r.qr;
 }catch(e){if(isCurrent())mstatus.textContent=e.message}
}
async function plans(){
 showModal("VIP Membership");
 const view=node("div",undefined,"vip-ticket-view"),owner=profile?.username;
 const current=()=>view.isConnected&&modal.open&&profile?.username===owner&&$("modal-title").textContent==="VIP Membership";
 const benefits=node("section",undefined,"vip-benefits");
 benefits.setAttribute("aria-label","VIP benefits");
 const tiles=node("div",undefined,"benefit-grid");
 const items=[["∞","Unlimited files"],["✓","No shortlink verification"],["▶","Watch & download"],["↗","Linked Telegram VIP"]];
 for(const [symbol,title] of items){const row=node("div",undefined,"benefit-row"),icon=node("span",symbol,"benefit-icon");icon.setAttribute("aria-hidden","true");row.append(icon,node("strong",title));tiles.append(row)}
 benefits.append(tiles);
 const heading=node("h3","Choose plan","ticket-heading"),list=node("div",undefined,"ticket-list"),loading=node("p","Loading plans…","note");
 list.append(loading);view.append(benefits,heading,list);content.append(view);
 try{
  const r=await api({action:"plans"});if(!current())return;
  list.replaceChildren();
  if(!r.enabled)list.append(node("p","Website QR payment is not enabled. Contact the administrator.","status-pill"));
  if(!r.plans.length)list.append(node("p","No membership plans available.","note"));
  const choices=[];
  for(const p of r.plans){
   const row=node("div",undefined,"gold-ticket"),info=node("div",undefined,"ticket-duration"),icon=node("span","▣","ticket-icon"),label=node("div",undefined,"ticket-label");
   icon.setAttribute("aria-hidden","true");label.append(node("strong",p.label),node("small",p.days+" days"));info.append(icon,label);
   const price=node("strong","₹"+p.price,"ticket-price");
   const choice=btn("Choose",async()=>{
    if(!current()||choice.disabled)return;
    choices.forEach(b=>b.disabled=true);choice.textContent="Wait…";
    try{await quote(p.id,current)}finally{if(current()){choices.forEach(b=>b.disabled=!r.enabled);choice.textContent="Choose"}}
   },"ticket-choose");
   choice.setAttribute("aria-label","Choose "+p.label+" plan, ₹"+p.price);choice.disabled=!r.enabled;choices.push(choice);
   row.append(info,price,choice);list.append(row);
  }
  if(r.orders.length){const history=node("section",undefined,"ticket-history");history.append(node("h3","Payment history"));for(const o of r.orders)history.append(node("p","#"+o.id+" • "+o.plan+" • ₹"+o.price+" • "+o.status,"order"));view.append(history)}
 }catch(e){if(current()){list.replaceChildren();mstatus.textContent=e.message}}
}
async function logout(){
 if(!profile||$("logout").disabled||!window.confirm("Log out of JK Cinema?"))return;
 $("logout").disabled=true;
 try{await api({action:"logout"});signout();location.replace("/cinema?auth=login")}
 catch(e){if(e.status===401){signout();location.replace("/cinema")}else{(modal.open?mstatus:$("status")).textContent=e.message}}
 finally{$("logout").disabled=false}
}
$("logout").addEventListener("click",logout);
function shareWebsiteQR(){
 if(!profile)return;
 showModal("Share Website QR");
 const canonical=document.querySelector('link[rel="canonical"]')?.href||location.origin+"/cinema";
 const view=node("div",undefined,"share-qr-view"),brand=node("strong","JK CINEMA CLUB","share-qr-brand");
 const qr=node("img",undefined,"share-website-qr");qr.alt="QR code for the public JK Cinema Club website";
 const save=node("a","↓ DOWNLOAD QR","primary");save.href="/cinema/share-qr.png";save.download="JK-Cinema-Club-QR.png";save.hidden=true;
 qr.addEventListener("load",()=>{save.hidden=false});
 qr.addEventListener("error",()=>{mstatus.textContent="QR unavailable. You can still copy the website link.";save.hidden=true;qr.hidden=true});
 const link=node("p",canonical,"share-qr-link");
 const copy=btn("COPY WEBSITE LINK",async()=>{try{await navigator.clipboard.writeText(canonical);mstatus.textContent="Website link copied."}catch{mstatus.textContent=canonical}},"secondary");
 view.append(brand,node("p","Scan with your phone camera to open the website. No Telegram required.","note"),qr,link,save,copy);
 if(navigator.share)view.append(btn("SHARE WEBSITE",async()=>{try{await navigator.share({title:"JK Cinema Club",url:canonical})}catch(e){if(e.name!=="AbortError")mstatus.textContent="Sharing unavailable. Copy the link instead."}}));
 view.append(btn("← MY ACCOUNT",account));content.append(view);qr.src="/cinema/share-qr.png";
}
function account(){
 showModal("My account");content.append(node("div",profile.username,"status-pill"),node("p",profile.free_mode?"Website free mode is active":profile.vip?"VIP active until "+new Date(profile.expiry*1000).toLocaleString():"Free membership","note"));
 const tools=node("div",undefined,"account-tools");
 if(profile.owner_stats){
  const panel=node("section",undefined,"owner-premium-mode"),head=node("div",undefined,"owner-premium-head"),state=node("span",profile.free_mode?"OFF":"ON",profile.free_mode?"premium-state is-off":"premium-state");
  head.append(node("strong","Website Premium"),state);
  const desc=node("p",profile.free_mode?"Unlimited free access for all website members.":"Regular VIP, verification and daily file limit apply.","note");
  const owner=profile.username,control=btn(profile.free_mode?"TURN PREMIUM ON":"TURN PREMIUM OFF",async()=>{
   if(profile?.username!==owner||!profile.owner_stats)return;
   const enable=profile.free_mode;
   if(!window.confirm(enable?"Turn website premium ON? Normal access rules will apply again.":"Turn website premium OFF? All signed-in website members get unlimited free access. Telegram bot VIP is unchanged."))return;
   control.disabled=true;
   try{
    const r=await api({action:"owner_premium_mode",premium_enabled:enable});
    if(profile?.username!==owner)return;
    if(!await refreshProfile())return;
    if(modal.open&&$("modal-title").textContent==="My account"&&panel.isConnected){account();mstatus.textContent=r.premium_enabled?"Website Premium ON.":"Website Premium OFF — free access active.";}
   }catch(e){if(panel.isConnected)mstatus.textContent=e.message}
   finally{control.disabled=false}
  },"primary");
  panel.append(head,desc,control);tools.append(panel)
 }
 if(profile.linked)tools.append(node("p","✓ Telegram account linked. VIP and file allowance are shared.","note"));
 else tools.append(btn("LINK MY TELEGRAM BOT",async()=>{try{const r=await api({action:"link"});const u=new URL(r.url);if(u.protocol!=="https:"||u.hostname!=="t.me")throw new Error("Invalid link.");const a=node("a","OPEN TELEGRAM TO LINK →","primary");a.href=u.href;a.target="_blank";a.rel="noopener";tools.append(a);mstatus.textContent="Tap the link, complete linking in the bot, then refresh."}catch(e){mstatus.textContent=e.message}}));
 tools.append(btn("▦ SHARE WEBSITE QR",shareWebsiteQR,"primary"));
 tools.append(btn("SHARE WEBSITE LINK",async()=>{try{await navigator.clipboard.writeText(location.origin+"/cinema");mstatus.textContent="Website link copied."}catch{mstatus.textContent=location.origin+"/cinema"}}));
 tools.append(btn("REFRESH MEMBERSHIP",async()=>{try{await refreshProfile();account()}catch(e){mstatus.textContent=e.message}}));
 tools.append(btn("APP & NOTIFICATION OPTIONS",()=>{modal.close();const settings=document.querySelector(".royal-settings");settings.open=true;settings.scrollIntoView({block:"center"})}));tools.append(btn("SIGN OUT",logout));content.append(tools)
}
document.querySelectorAll("[data-mode]").forEach(b=>b.addEventListener("click",()=>{mode=b.dataset.mode;$("query").value="";document.querySelectorAll("[data-mode]").forEach(x=>x.classList.toggle("active",x===b));$("heading").textContent=({latest:"Latest uploads",trending:"Trending this week",continue:"Continue watching",history:"Download history"}[mode]);load()}));
$("browse-movies").addEventListener("click",()=>{const item=featuredItems[featuredIndex];if(item){showModal("Trending movie");content.append(card(item));return}document.querySelector('[data-mode="latest"]').click();$("heading").focus({preventScroll:true});$("heading").scrollIntoView({block:"start",behavior:"instant"})});
$("search").addEventListener("submit",e=>{e.preventDefault();$("query").blur();if($("query").value.trim()){mode="latest";document.querySelectorAll("[data-mode]").forEach(b=>b.classList.toggle("active",b.dataset.mode==="latest"));$("heading").textContent="Search results"}else if(mode==="latest")$("heading").textContent="Latest uploads";load()});$("refresh").addEventListener("click",()=>{refreshProfile().catch(()=>{});refreshFeatured();load()});$("more").addEventListener("click",()=>load(false));$("vip").addEventListener("click",plans);$("verify").addEventListener("click",verify);$("account").addEventListener("click",account);
async function initialize(){
 $("session-loading").hidden=false;$("session-status").textContent="Checking account…";$("session-retry").hidden=true;
 $("login").hidden=true;$("app").hidden=true;
 if(!ownerPrompt){if(await refreshProfile(true))load();if(new URLSearchParams(location.search).get("verification")==="expired"){history.replaceState(null,"","/cinema");toast("Verification link expired","Please verify again.",false)}return}
 $("login-kicker").textContent="PRIVATE CINEMA ACCESS";$("login-title").textContent="Owner Login";$("login-description").textContent="Enter your permanent owner passcode to continue.";
 $("auth").hidden=true;$("member-login").hidden=false;$("owner-login").open=true;$("owner-submit").disabled=true;
 await request("/cinema/auth",{action:"owner_reauth"});ownerReady=true;$("owner-submit").disabled=false;
 $("session-loading").hidden=true;$("login").hidden=false;
}
function initializeSession(){
 initialize().catch(e=>{$("session-status").textContent=e.message||"Could not open JK Cinema. Check your connection.";$("session-retry").hidden=false});
}
$("session-retry").addEventListener("click",initializeSession);
initializeSession();

setInterval(()=>{if(profile&&!document.hidden)refreshProfile().catch(()=>{})},60000);
setInterval(checkNotices,10000);
setInterval(refreshLibraryCount,30000);
setInterval(()=>{if(profile&&!document.hidden&&!modal.open)refreshFeatured()},300000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refreshLibraryCount()});
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&profile)checkNotices()});

function liveVerificationPanel(owner){
 const box=node("section",undefined,"live-verification"),header=node("div",undefined,"verification-head");
 header.append(node("h3","✓ Live Verification"),node("span","WEBSITE / APP","verification-badge"));
 const grid=node("div",undefined,"owner-grid"),today=node("div"),total=node("div"),todayValue=node("strong","—"),totalValue=node("strong","—");
 today.append(todayValue,node("small","Today (IST)"));total.append(totalValue,node("small","Total verified"));grid.append(today,total);
 const latest=node("p","Loading verification activity…","note");box.append(header,grid,latest);content.append(box);
 let busy=false,timer=null;
 const current=()=>box.isConnected&&modal.open&&$("modal-title").textContent==="Private owner"&&profile?.username===owner&&!!profile.owner_stats;
 async function refresh(){
  if(!current()){clearInterval(timer);return}
  if(busy||document.hidden)return;busy=true;
  try{
   const r=await api({action:"owner_verification"});if(!current())return;
   todayValue.textContent=Number(r.today).toLocaleString("en-IN");totalValue.textContent=Number(r.total).toLocaleString("en-IN");
   if(!r.latest)latest.textContent="No website verification recorded yet.";
   else{
    const time=new Date(r.latest.verified_at*1000).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"});
    const expiry=new Date(r.latest.expiry*1000).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"});
    latest.replaceChildren(node("strong","Latest: "+r.latest.username),node("span","Verified: "+time),node("span","Valid until: "+expiry))
   }
  }catch(e){if(current())latest.textContent=e.message}
  finally{busy=false}
 }
 timer=setInterval(refresh,10000);refresh();
}
async function ownerDashboard(){
 if(!profile?.owner_stats)return;showModal("Private owner");
 const owner=profile.username;
 const ownerTools=node("div",undefined,"account-tools");ownerTools.append(btn("◆ MANAGE MEMBERS",()=>manageMembers(),"primary"),btn("₹ PAYMENT APPROVALS",()=>ownerPayments(),"primary"),btn("LIVE CHAT INBOX",()=>supportInbox(),"secondary"));content.append(ownerTools);liveVerificationPanel(owner);
 try{
 const r=await api({action:"owner_dashboard"});if(profile?.username!==owner||!profile?.owner_stats||!modal.open||$("modal-title").textContent!=="Private owner")return;
 const s=profile.owner_stats,grid=node("div",undefined,"owner-grid");
 for(const [label,value] of [["Registered",s.registered],["Signed in",s.signed_in],["Active 5 min",s.online],["Active VIP",r.active_vip],["Pending payments",r.pending_payments],["Approved payments",r.approved_payments],["Approved amount","₹"+Number(r.approved_amount).toLocaleString()],["Download requests",r.download_requests],["Tracked titles",r.watched_titles],["Catalogue files",r.catalogue_files]]){
 const tile=node("div");tile.append(node("strong",typeof value==="number"?value.toLocaleString():value),node("small",label));grid.append(tile)}
 content.append(grid,node("p","Private website statistics. Downloads count authorized requests, not completed transfers.","note"));
 }catch(e){mstatus.textContent=e.message}
}
$("owner-dashboard").addEventListener("click",ownerDashboard);
let pushBusy=false,pushEnabled=false,pushGeneration=0;
function pushSupported(){return "serviceWorker" in navigator&&"PushManager" in window&&"Notification" in window}
function updatePushButton(){const b=$("push-notifications");b.textContent=pushEnabled?"🔔 NOTIFICATIONS ON":"🔔 ENABLE NOTIFICATIONS";b.disabled=pushBusy}
function pushKey(value){
 const raw=atob(value.replace(/-/g,"+").replace(/_/g,"/")+"=".repeat((4-value.length%4)%4));
 return Uint8Array.from(raw,c=>c.charCodeAt(0))
}
async function syncPush(){
 const user=profile?.username,g=++pushGeneration;
 pushEnabled=false;updatePushButton();
 if(!user||!pushSupported()||Notification.permission!=="granted")return;
 const reg=await navigator.serviceWorker.ready,sub=await reg.pushManager.getSubscription();
 if(!sub||profile?.username!==user||g!==pushGeneration)return;
 await api({action:"push_subscribe",subscription:sub.toJSON()});
 if(profile?.username===user&&g===pushGeneration){pushEnabled=true;updatePushButton()}
}
async function togglePush(){
 if(!profile||pushBusy)return;
 if(!pushSupported()){toast("Notifications unavailable","Open JK Cinema in Chrome with notification support.",false);return}
 const user=profile.username,g=++pushGeneration;
 pushBusy=true;updatePushButton();
 try{
  if(!pushEnabled&&Notification.permission!=="granted"){
   const permission=await Notification.requestPermission();
   if(permission!=="granted"){toast("Notifications not enabled","Allow notifications in your browser settings.",false);return}
  }
  const reg=await navigator.serviceWorker.ready;
  let sub=await reg.pushManager.getSubscription();
  if(profile?.username!==user||g!==pushGeneration)return;
  if(pushEnabled&&sub){
   await api({action:"push_unsubscribe",endpoint:sub.endpoint});await sub.unsubscribe();pushEnabled=false;toast("Notifications off","New upload notifications disabled.");
  }else{
   const r=await api({action:"push_key"});
   if(!sub)sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:pushKey(r.public_key)});
   if(profile?.username!==user||g!==pushGeneration)return;
   await api({action:"push_subscribe",subscription:sub.toJSON()});pushEnabled=true;toast("Notifications enabled","New uploads will notify automatically.");
  }
 }catch(e){toast("Notifications unavailable",e.message||"Check your browser notification permission.",false)}
 finally{pushBusy=false;updatePushButton()}
}
$("push-notifications").addEventListener("click",togglePush);
let installPrompt=null;
function updateInstall(){const installed=matchMedia("(display-mode: standalone)").matches||navigator.standalone===true;for(const id of ["install-login","install-app"])$(id).hidden=installed}
window.addEventListener("beforeinstallprompt",e=>{e.preventDefault();installPrompt=e});
window.addEventListener("appinstalled",()=>{installPrompt=null;for(const id of ["install-login","install-app"])$(id).hidden=true;toast("App installed","JK Cinema is on your device.")});
async function installApp(){
 if(installPrompt){const prompt=installPrompt;installPrompt=null;try{await prompt.prompt();await prompt.userChoice;return}catch{}}
 showModal("Install JK Cinema");content.append(node("p","Android: Open Chrome’s ⋮ menu, then choose Install app or Add to Home screen.","note"),node("p","iPhone: In Safari, tap Share, then Add to Home Screen.","note"),node("p","An internet connection is needed to watch and download.","note"))
}
$("install-app").addEventListener("click",installApp);$("install-login").addEventListener("click",installApp);updateInstall();
if("serviceWorker" in navigator)navigator.serviceWorker.register("/cinema/sw.js",{scope:"/cinema"}).catch(()=>{});
window.addEventListener("pagehide",()=>{for(const v of content.querySelectorAll("video"))v._saveProgress?.()});
document.addEventListener("visibilitychange",()=>{if(document.hidden)for(const v of content.querySelectorAll("video"))v._saveProgress?.()});


let supportView=0,supportTimer=null,supportUnreadBusy=false;
function stopSupport(){supportView++;clearInterval(supportTimer);supportTimer=null}
modal.addEventListener("close",()=>{const wasSupport=!!supportTimer;stopSupport();if(wasSupport)refreshSupportUnread()});
async function refreshSupportUnread(){
 if(!profile||document.hidden||supportUnreadBusy||supportTimer)return;
 supportUnreadBusy=true;const user=profile.username;
 try{const r=await api({action:"support_status"});if(profile?.username!==user)return;const count=Number(r.unread)||0,b=$("support-unread");b.hidden=count<=0;b.textContent=count>99?"99+":String(count);$("support-chat").setAttribute("aria-label","Live Chat"+(count?" • "+count+" unread messages":""))}catch{}finally{supportUnreadBusy=false}
}
setInterval(refreshSupportUnread,20000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refreshSupportUnread()});

function supportInbox(offset=0){
 if(!profile?.owner_stats)return;
 stopSupport();showModal("Live chat inbox");const view=supportView,user=profile.username,heading=node("p","Member conversations • auto-refresh","note"),list=node("div",undefined,"support-list"),nav=node("div",undefined,"quick-actions");
 content.append(heading,list,nav);list.append(node("p","Loading messages…","note"));
 const current=()=>view===supportView&&modal.open&&$("modal-title").textContent==="Live chat inbox"&&profile?.username===user&&!!profile.owner_stats;
 let busy=false,last="";
 async function refresh(){if(!current()||busy||document.hidden)return;busy=true;try{
 const r=await api({action:"support_threads",offset});if(!current())return;const key=JSON.stringify([r.threads,r.more]);if(key===last)return;last=key;list.replaceChildren();nav.replaceChildren();
 for(const t of r.threads){const b=btn("",()=>supportChat(t.id,t.username),"support-thread"),top=node("div",undefined,"support-thread-head");top.append(node("strong",t.username));if(t.unread>0)top.append(node("span",String(t.unread)+" NEW","support-thread-unread"));b.append(top,node("span",(t.from_owner?"Replied: ":"Member: ")+t.preview));list.append(b)}
 if(!r.threads.length)list.append(node("p","No member messages yet.","note"));
 if(offset)nav.append(btn("← Previous",()=>supportInbox(Math.max(0,offset-50))));if(r.more)nav.append(btn("Next →",()=>supportInbox(offset+50)));nav.append(btn("↻ Refresh",refresh));
 mstatus.textContent="";
 }catch(e){if(current())mstatus.textContent=e.message}finally{busy=false}}
 refresh();supportTimer=setInterval(()=>{if(current())refresh();else stopSupport()},5000)
}

function supportChat(id=null,name=null){
 stopSupport();const title=id?"Live Chat • "+name:"Live support";showModal(title);const view=supportView,username=profile?.username;
 const current=()=>modal.open&&view===supportView&&profile?.username===username&&$("modal-title").textContent===title;
 if(id)content.append(btn("← Back to inbox",()=>supportInbox()));else content.append(node("p","Chat directly with the JK Cinema owner. If offline, your message stays in the inbox. Never share a password, OTP or payment PIN.","note"));
 const presence=node("div","Checking availability…","support-presence");
 presence.setAttribute("role","status");content.append(presence);
 const thread=node("div",undefined,"support-messages"),form=node("form",undefined,"support-compose"),input=node("textarea"),send=node("button","SEND →","primary");
 thread.setAttribute("role","log");thread.setAttribute("aria-live","polite");input.placeholder="Write your message…";input.maxLength=1500;input.required=true;input.rows=2;send.type="submit";form.append(input,send);content.append(thread,form);
 let busy=false,sending=false,last="",forceBottom=true;
 const base=id?{account_id:id}:{};
 async function read(){if(!current()||busy||document.hidden)return;busy=true;try{
 const r=await api({action:"support_read",...base});if(!current())return;
 presence.textContent=r.peer_online?(id?"● Member online":"● Owner online"):(id?"○ Member offline":"○ Owner not currently active");
 presence.classList.toggle("online",!!r.peer_online);
 const key=r.messages.at(-1)?.id||"empty";if(key===last)return;
 const stay=thread.scrollTop,nearBottom=thread.scrollHeight-thread.clientHeight-stay<80;last=key;thread.replaceChildren();
 if(!r.messages.length)thread.append(node("p","No messages yet. Start the conversation.","note"));
 for(const m of r.messages){const bubble=node("div",undefined,"support-bubble"+(m.from_owner===!!id?" mine":""));bubble.append(node("small",(m.from_owner?"Owner":"Member")+" • "+new Date(m.created*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"})),node("p",m.message));thread.append(bubble)}
 thread.scrollTop=forceBottom||nearBottom?thread.scrollHeight:stay;forceBottom=false;mstatus.textContent="";
 }catch(e){if(current())mstatus.textContent=e.message}finally{busy=false}}
 form.addEventListener("submit",async e=>{e.preventDefault();if(!current()||sending||!input.value.trim())return;sending=true;send.disabled=true;const message=input.value.trim();try{await api({action:"support_send",...base,message});if(current()){if(input.value.trim()===message)input.value="";forceBottom=true;mstatus.textContent="";await read()}}catch(e){if(current())mstatus.textContent=e.message}finally{sending=false;send.disabled=false}});
 read();supportTimer=setInterval(()=>{if(current())read();else stopSupport()},4000)
}
$("support-chat").addEventListener("click",()=>profile?.owner_stats?supportInbox():supportChat());

function externalPlayers(box,grant,video){
 const resume=btn("▶ BACK TO BROWSER PLAYER",()=>{video.src=grant.stream_url;video.preload="metadata";video.load();resume.hidden=true},"secondary");
 resume.hidden=true;
 function handoff(){
  video._saveProgress?.();video.pause();
  if(video.hasAttribute("src")){video.removeAttribute("src");video.load()}
  resume.hidden=false;
 }
 box.append(node("h3","Open in video player"),node("p","Recommended: Use MX Player, PLAYit or VLC for the best viewing experience.","note"));
 const enable=btn("LOAD PLAYER OPTIONS",async()=>{
  enable.disabled=true;enable.textContent="Preparing…";
  try{
   const r=await api({action:"external_player",token:grant.stream_url.split("/").pop()});
   if(!/^\/externalmedia\/[A-Za-z0-9_-]{43}\/video\.(?:mp4|m4v|webm|mkv|mov)$/.test(r.url))throw new Error("Invalid player link.");
   if(!box.isConnected)return;
   const u=new URL(r.url,location.origin),grid=node("div",undefined,"external-grid");
   const mime=({mkv:"video/x-matroska",webm:"video/webm",mov:"video/quicktime"}[u.pathname.split(".").pop()]||"video/mp4");
   const android=/Android/i.test(navigator.userAgent);
   for(const [label,pkg] of [["MX Player","com.mxtech.videoplayer.ad"],["PLAYit","com.playit.videoplayer"],["VLC","org.videolan.vlc"]]){
    const a=node("a","▶ "+label,"secondary external-choice");
    a.href="intent://"+u.host+u.pathname+"#Intent;scheme=https;action=android.intent.action.VIEW;type="+mime+";package="+pkg+";S.browser_fallback_url="+encodeURIComponent("https://play.google.com/store/apps/details?id="+pkg)+";end";
    a.addEventListener("click",handoff);if(android)grid.append(a);
   }
   const input=node("input");input.type="text";input.readOnly=true;input.value=u.href;input.setAttribute("aria-label","Private player URL");
   const copy=btn("COPY PLAYER LINK",async()=>{handoff();try{await navigator.clipboard.writeText(u.href);copy.textContent="COPIED ✓"}catch{input.hidden=false;input.select()}});
   input.hidden=true;box.replaceChildren(node("h3","Open in video player"),node("p","Recommended: Use MX Player, PLAYit or VLC for the best viewing experience.","note"),grid,copy,resume,input,node("p","If an app does not open, paste the private link into its Open Network Stream option. Keep this temporary link private; anyone holding it may play until it expires or you sign out.","note"));
  }catch(e){enable.disabled=false;enable.textContent="TRY AGAIN";mstatus.textContent=e.message}
  },"secondary");box.append(enable,node("p","MX Player · PLAYit · VLC","note"));enable.click();
}

async function ownerPayments(status="pending",offset=0,notice=""){
 if(!profile?.owner_stats)return;
 showModal("Payment approvals");
 const owner=profile.username,view=node("div",undefined,"member-manager");
 const current=()=>view.isConnected&&modal.open&&$("modal-title").textContent==="Payment approvals"&&profile?.username===owner&&!!profile.owner_stats;
 view.append(btn("← PRIVATE OWNER",ownerDashboard,"secondary"));
 const tabs=node("div",undefined,"payment-tabs");
 for(const [value,label] of [["pending","Pending"],["approved","Approved"],["rejected","Rejected"]]){
  const tab=btn(label,()=>ownerPayments(value,0),status===value?"primary":"secondary");tab.setAttribute("aria-pressed",String(status===value));tabs.append(tab)
 }
 view.append(tabs,btn("↻ REFRESH",()=>ownerPayments(status,offset),"secondary"));
 if(notice)view.append(node("p",notice,"status-pill"));
 if(status==="pending")view.append(node("p","Check the actual BharatPe receipt, received amount and UTR before approving. A submitted UTR alone is not proof of payment.","note"));
 const list=node("div",undefined,"member-list");list.append(node("p","Loading payments…","note"));view.append(list);content.append(view);
 try{
  const r=await api({action:"owner_payments",status,offset});if(!current())return;list.replaceChildren();
  if(!r.payments.length)list.append(node("p","No "+status+" website payments.","note"));
  for(const payment of r.payments){
   const card=node("div",undefined,"member-row"),top=node("div",undefined,"member-row-top"),details=node("div");
   details.append(node("strong",payment.username),node("small","Payment #"+payment.id+" • "+(payment.linked?"Telegram linked":"Website only")));
   top.append(details,node("span",payment.status.toUpperCase(),"member-link"));card.append(top);
   card.append(node("h3","₹"+Number(payment.price).toLocaleString("en-IN")+" • "+payment.days+" days"),node("p","UTR: "+payment.utr,"note"));
   if(payment.status==="pending"){
    if(payment.disabled)card.append(node("p","Account disabled. Approval unavailable.","note"));
    const actions=node("div",undefined,"payment-actions");
    const approve=btn("✓ APPROVE",()=>review("approve"),"primary"),reject=btn("✕ REJECT",()=>review("reject"),"secondary");
    approve.disabled=payment.disabled;
    async function review(decision){
     if(!current()||reject.disabled)return;
     const accept=decision==="approve";
     if(accept&&payment.disabled)return;
     const question=accept?"Confirm you have verified receipt of ₹"+payment.price+" with UTR "+payment.utr+". Activate "+payment.days+" days of VIP for "+payment.username+"?":"Reject payment #"+payment.id+" from "+payment.username+"?";
     if(!window.confirm(question))return;
     approve.disabled=true;reject.disabled=true;
     try{
      const result=await api({action:"owner_review_payment",payment_id:payment.id,decision,payment_verified:accept});
      if(current()){await ownerPayments(status,0,"Payment #"+payment.id+" "+result.status+(accept?" • VIP activated.":"."));refreshProfile().catch(()=>{})}
     }catch(e){if(current()){if(e.status===409){await ownerPayments(status,0,e.message)}else mstatus.textContent=e.message}}
     finally{approve.disabled=payment.disabled;reject.disabled=false}
    }
    actions.append(approve,reject);card.append(actions)
   }
   list.append(card)
  }
  const nav=node("div",undefined,"quick-actions");if(offset)nav.append(btn("← Previous",()=>ownerPayments(status,Math.max(0,offset-30))));if(r.more)nav.append(btn("Next →",()=>ownerPayments(status,offset+30)));view.append(nav)
 }catch(e){if(current())mstatus.textContent=e.message}
}

async function manageMembers(query="",offset=0,notice=""){
 if(!profile?.owner_stats)return;
 showModal("Manage members");
 const owner=profile.username,view=node("div",undefined,"member-manager");
 const current=()=>view.isConnected&&modal.open&&$("modal-title").textContent==="Manage members"&&profile?.username===owner&&!!profile.owner_stats;
 const search=node("form",undefined,"member-search"),field=node("input"),find=node("button","FIND","primary");
 field.placeholder="Search username";field.maxLength=32;field.value=query;field.setAttribute("aria-label","Search member username");find.type="submit";
 search.append(field,find);view.append(btn("← PRIVATE OWNER",ownerDashboard,"secondary"),search);
 if(notice)view.append(node("p",notice,"status-pill"));
 const list=node("div",undefined,"member-list");list.append(node("p","Loading members…","note"));view.append(list);content.append(view);
 search.addEventListener("submit",e=>{e.preventDefault();manageMembers(field.value.trim(),0)});
 try{
  const r=await api({action:"owner_members",q:query,offset});if(!current())return;list.replaceChildren();
  if(!r.members.length)list.append(node("p","No matching members.","note"));
  for(const member of r.members){
   const card=node("div",undefined,"member-row"),top=node("div",undefined,"member-row-top"),details=node("div");
   details.append(node("strong",member.username),node("small",member.blocked?"Restricted":member.vip?"VIP until "+new Date(member.expiry*1000).toLocaleDateString("en-IN"):"Free member"));
   top.append(details,node("span",member.linked?"Telegram linked":"Website only","member-link"));card.append(top);
   let busy=false,remove=null,give=null,days=null;
   if(!member.blocked){
    const form=node("form",undefined,"member-grant");days=node("input");give=node("button","GIVE VIP","primary");days.type="number";days.min="1";days.max="3650";days.step="1";days.required=true;days.inputMode="numeric";days.placeholder="Days";days.setAttribute("aria-label","VIP duration in days for "+member.username);give.type="submit";form.append(days,give);
    let requestId=null,lastDays=null;
    form.addEventListener("submit",async e=>{
     e.preventDefault();if(!current()||busy||give.disabled||!form.reportValidity())return;
     const duration=Number(days.value);if(!Number.isInteger(duration)||duration<1||duration>3650)return;
     const scope=member.linked?"Website + linked Telegram VIP":"Website VIP";
     if(!window.confirm("Grant "+duration+" days of "+scope+" to "+member.username+"? Existing VIP days will be extended."))return;
     if(requestId===null||lastDays!==duration){requestId=Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,"0")).join("");lastDays=duration}
     busy=true;give.disabled=true;days.disabled=true;if(remove)remove.disabled=true;give.textContent="SAVING…";
     try{const result=await api({action:"owner_grant_vip",account_id:member.id,days:duration,request_id:requestId});if(!current())return;
      const message=member.username+" • VIP until "+new Date(result.expiry*1000).toLocaleDateString("en-IN");
      await manageMembers(query,offset,message);refreshProfile().catch(()=>{})
     }catch(err){if(current())mstatus.textContent=err.message}
     finally{busy=false;give.disabled=false;days.disabled=false;if(remove)remove.disabled=false;give.textContent="GIVE VIP"}
    });
    card.append(form)
   }
   if(member.vip){
    remove=btn("REMOVE WEBSITE VIP",async()=>{
     if(!current()||busy)return;
     if(!window.confirm("Remove current VIP from "+member.username+" on JK Cinema website only? Their Telegram bot VIP and payment history will remain unchanged."))return;
     busy=true;remove.disabled=true;if(give)give.disabled=true;if(days)days.disabled=true;remove.textContent="REMOVING…";
     try{
      await api({action:"owner_remove_vip",account_id:member.id,expected_expiry:member.expiry});
      if(!current())return;
      await manageMembers(query,offset,member.username+" • Website VIP removed");refreshProfile().catch(()=>{});
     }catch(err){if(current())mstatus.textContent=err.message}
     finally{busy=false;remove.disabled=false;remove.textContent="REMOVE WEBSITE VIP";if(give)give.disabled=false;if(days)days.disabled=false}
    },"secondary remove-site-vip");
    card.append(remove)
   }
   list.append(card)
  }
  const nav=node("div",undefined,"quick-actions");if(offset)nav.append(btn("← Previous",()=>manageMembers(query,Math.max(0,offset-30))));if(r.more)nav.append(btn("Next →",()=>manageMembers(query,offset+30)));view.append(nav,node("p","Grant 1–3650 days. Existing active membership is extended. Linked accounts receive website and Telegram VIP when granted. Remove Website VIP leaves Telegram VIP unchanged; a later renewal restores linked website VIP.","note"))
 }catch(e){if(current())mstatus.textContent=e.message}
}


