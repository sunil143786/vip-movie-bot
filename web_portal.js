"use strict";
const $=id=>document.getElementById(id);
const modal=$("modal"),content=$("modal-content"),mstatus=$("modal-status");
let profile=null,mode="latest",offset=0,loading=false,version=0;
let ownerPrompt=new URLSearchParams(location.search).get("owner")==="1",ownerReady=!ownerPrompt;
let noticesBusy=false,toastBusy=false;const toastQueue=[];
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
function btn(text,fn,cls="secondary"){const b=node("button",text,cls);b.type="button";b.addEventListener("click",fn);return b}
async function request(path,data){
 const resp=await fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify(data),cache:"no-store"});
 let value;try{value=await resp.json()}catch{throw new Error(await resp.text().catch(()=> "Request failed.")||"Request failed.")}
 if(!resp.ok){const err=new Error(value.error||"Request failed.");err.code=value.code;err.status=resp.status;throw err}
 return value
}
const api=data=>request("/cinema/api",data);
function applyProfile(p){
 profile=p;$("login").hidden=true;$("app").hidden=false;$("vip").hidden=p.free_mode;
 $("greeting").textContent="WELCOME, "+p.username.toUpperCase();$("quota").textContent=p.free_mode?"Unlimited free access":p.vip?"Unlimited file access":p.remaining+" / "+p.limit+" files left today";
 $("meter-fill").style.width=(p.vip||p.free_mode?100:p.remaining/p.limit*100)+"%";$("vip").textContent=p.vip?"◆ VIP ACTIVE":"◆ GET VIP";
 $("verify").hidden=p.free_mode;$("verify").textContent=p.verified?"✓ ACCESS VERIFIED":"♻ VERIFY FREE ACCESS";
 $("owner-code").value="";$("owner-login").open=false;
 const stats=p.owner_stats;$("owner-stats").hidden=!stats;$("owner-badge").hidden=!stats;
 $("member-count").textContent=stats?Number(stats.registered||0).toLocaleString():"—";$("login-count").textContent=stats?Number(stats.signed_in||0).toLocaleString():"—";$("online-count").textContent=stats?Number(stats.online||0).toLocaleString():"—";
}
function signout(){profile=null;toastQueue.length=0;$("toast").hidden=true;$('owner-stats').hidden=true;$('owner-badge').hidden=true;for(const id of ['member-count','login-count','online-count'])$(id).textContent='—';$("app").hidden=true;$("vip").hidden=true;$("login").hidden=false;$("password").value="";$("owner-code").value="";if(modal.open)modal.close()}
async function refreshProfile(){try{applyProfile(await api({action:"profile"}));checkNotices();return true}catch(e){if(e.status===401){signout();return false}throw e}}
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
   if(n.kind==="payment"){
    if(modal.open&&$("modal-title").textContent==="BharatPe payment")modal.close();
    toast("Payment complete",(profile?.vip?"VIP active • ":"")+n.duration+" days added")
   }
  }
 }catch{}finally{noticesBusy=false}
}
async function auth(action){
 if(ownerPrompt)return;
 const name=$("username").value,pass=$("password").value;
 if(!$("auth").reportValidity())return;
 $("signin").disabled=$("register").disabled=true;$("auth-status").textContent="Please wait…";
 try{await request("/cinema/auth",{action,username:name,password:pass});$("password").value="";$("auth-status").textContent="";await refreshProfile();load()}
 catch(e){$("auth-status").textContent=e.message}finally{$("signin").disabled=$("register").disabled=false}
}
$("auth").addEventListener("submit",e=>{e.preventDefault();auth("login")});$("register").addEventListener("click",()=>auth("register"));
$("owner-auth").addEventListener("submit",async e=>{
 e.preventDefault();if(!ownerReady)return;const code=$("owner-code").value;if(!code)return;
 $("owner-submit").disabled=$("signin").disabled=$("register").disabled=true;$("auth-status").textContent="Checking owner code…";
 try{await request("/cinema/auth",{action:"owner",code});$("owner-code").value="";$("auth-status").textContent="";if(await refreshProfile()){if(ownerPrompt){ownerPrompt=false;history.replaceState(null,"","/cinema");$("auth").hidden=false;$("member-login").hidden=true;$("login-kicker").textContent="YOUR CINEMA ACCOUNT";$("login-title").textContent="Find your next favourite.";$("login-description").textContent="Sign in or create a free account. Telegram is not required."}load()}}
 catch(e){$("auth-status").textContent=e.message}
 finally{$("owner-submit").disabled=$("signin").disabled=$("register").disabled=false}
});
function showModal(title){$("modal-title").textContent=title;stopVideo();content.replaceChildren();mstatus.textContent="";if(!modal.open)modal.showModal()}
$("close").addEventListener("click",()=>modal.close());
function size(n){return n>=1073741824?(n/1073741824).toFixed(2)+" GB":(n/1048576).toFixed(1)+" MB"}
function stopVideo(){for(const v of content.querySelectorAll("video")){v.pause();v.removeAttribute("src");v.load()}}
modal.addEventListener("close",stopVideo);
function card(item){
 const row=node("article",undefined,"card"),icon=node("div","▸","tile"),box=node("div",undefined,"item");box.append(node("h3",item.name),node("p",size(item.size)+" • Media file"));
 const controls=node("div",undefined,"file-actions");let grant=null;
 async function open(watch){
  play.disabled=get.disabled=true;const pressed=watch?play:get;pressed.textContent="PREPARING…";
  try{
   if(!grant||grant.expires<=Date.now()/1000+5){grant=await api({action:"download",id:item.id});if(!/^\/webdownload\/[A-Za-z0-9_-]{43}$/.test(grant.url)||!/^\/webmedia\/[A-Za-z0-9_-]{43}$/.test(grant.stream_url))throw new Error("Invalid media link.");refreshProfile().catch(()=>{})}
   if(watch){
    showModal(item.name);const video=node("video",undefined,"player");video.controls=true;video.playsInline=true;video.preload="metadata";video.src=grant.stream_url;
    const download=node("a","DOWNLOAD FILE ↓","primary media-download");download.href=grant.url;download.download="";
    video.addEventListener("error",()=>{mstatus.textContent="This browser could not play the file. Try Download or another browser."});
    content.append(video,download,node("p","Use the player controls to play, pause or seek. Some formats and codecs require downloading.","note"));
   }else{const link=node("a");link.href=grant.url;link.download="";document.body.append(link);link.click();link.remove()}
  }catch(e){grant=null;$("status").textContent=e.message;if(e.code==="verify")verify();else if(e.code==="limit")plans()}
  finally{play.textContent="▶ WATCH ONLINE";get.textContent="↓ DOWNLOAD";play.disabled=get.disabled=false}
 }
 const play=btn("▶ WATCH ONLINE",()=>open(true),"watch"),get=btn("↓ DOWNLOAD",()=>open(false),"get");controls.append(play,get);row.append(icon,box,controls);return row
}
async function load(reset=true){
 if(!profile||(!reset&&loading))return;loading=true;const v=++version;if(reset){offset=0;$("results").replaceChildren()};$("more").hidden=true;$("status").textContent="Loading…";
 try{const r=await api({action:"catalogue",q:$("query").value.trim(),mode,offset});if(v!==version)return;const frag=document.createDocumentFragment();r.items.forEach(i=>frag.append(card(i)));$("results").append(frag);offset+=r.items.length;$("more").hidden=!r.more;$("status").textContent=$("results").children.length?"":"No matching files found."}
 catch(e){if(v===version)$("status").textContent=e.message}finally{if(v===version)loading=false}
}
async function verify(){
 showModal("Free verification");content.append(node("p","Complete one verification to unlock free streaming and downloads. VIP members skip this step.","note"));const start=btn("START VERIFICATION →",async()=>{
  start.disabled=true;try{const r=await api({action:"verify"});if(r.ok){await refreshProfile();mstatus.textContent="Access is verified.";return}const u=new URL(r.url);if(u.protocol!=="https:"||!["softurl.in","www.softurl.in"].includes(u.hostname))throw new Error("Invalid verification link.");window.location.assign(u.href)}catch(e){mstatus.textContent=e.message}finally{start.disabled=false}
 },"secondary");const choices=node("div",undefined,"account-tools");choices.append(start,btn("◆ GET VIP — SKIP VERIFICATION",plans,"primary"));content.append(choices)
}
async function quote(plan){
 try{const r=await api({action:"quote",plan});showModal("BharatPe payment");const pic=node("img",undefined,"qr");pic.src=r.qr;pic.alt="Merchant payment QR";const instructions=node("p","Amount: ₹"+r.price+" • "+r.days+" days. Pay the exact amount only after checking the recipient. Enter the actual 12-digit UTR/RRN from your receipt. VIP activates after admin approval.","note");
 const form=node("form",undefined,"payform"),label=node("label","Payment UTR"),input=node("input");input.inputMode="numeric";input.pattern="[0-9]{12}";input.maxLength=12;input.required=true;input.placeholder="12-digit UTR";label.append(input);
 const submit=node("button","SUBMIT FOR APPROVAL","primary");submit.type="submit";submit.disabled=true;pic.addEventListener("load",()=>submit.disabled=false);pic.addEventListener("error",()=>mstatus.textContent="QR could not load. Do not pay.");
 form.append(label,submit);form.addEventListener("submit",async e=>{e.preventDefault();submit.disabled=true;try{const r=await api({action:"receipt",utr:input.value.trim()});mstatus.textContent="Receipt #"+r.id+" submitted. Wait for admin approval.";form.remove()}catch(err){mstatus.textContent=err.message;submit.disabled=false}});content.append(instructions,pic,form,node("p","Never share your UPI PIN, OTP or card information.","note"))
 }catch(e){mstatus.textContent=e.message}
}
async function plans(){
 showModal("VIP Membership");
 const benefits=node("section",undefined,"vip-benefits");
 benefits.append(node("h3","VIP benefits"));
 const tiles=node("div",undefined,"benefit-grid");
 const items=[["∞","Unlimited files"],["✓","No shortlink verification"],["▶","Watch & download"],["↗","Linked Telegram VIP"]];
 for(const [symbol,title] of items){const row=node("div",undefined,"benefit-row"),icon=node("span",symbol,"benefit-icon");icon.setAttribute("aria-hidden","true");row.append(icon,node("strong",title));tiles.append(row)}
 benefits.append(tiles);
 content.append(benefits,node("h3","Choose your plan"));
 try{const r=await api({action:"plans"});if(!r.enabled)content.append(node("p","Website QR payment is not enabled. Contact the administrator.","status-pill"));
 for(const p of r.plans){const row=node("div",undefined,"plan");const info=node("div");info.append(node("strong",p.label),node("div","₹"+p.price+" • "+p.days+" days","note"));const b=btn("SELECT PLAN",()=>quote(p.id),"primary");b.disabled=!r.enabled;row.append(info,b);content.append(row)}
 if(r.orders.length){content.append(node("h3","Payment history"));for(const o of r.orders)content.append(node("p","#"+o.id+" • "+o.plan+" • ₹"+o.price+" • "+o.status,"order"))}
 }catch(e){mstatus.textContent=e.message}
}
function account(){
 showModal("My account");content.append(node("div",profile.username,"status-pill"),node("p",profile.free_mode?"Website free mode is active":profile.vip?"VIP active until "+new Date(profile.expiry*1000).toLocaleString():"Free membership","note"));
 const tools=node("div",undefined,"account-tools");
 if(profile.linked)tools.append(node("p","✓ Telegram account linked. VIP and file allowance are shared.","note"));
 else tools.append(btn("LINK MY TELEGRAM BOT",async()=>{try{const r=await api({action:"link"});const u=new URL(r.url);if(u.protocol!=="https:"||u.hostname!=="t.me")throw new Error("Invalid link.");const a=node("a","OPEN TELEGRAM TO LINK →","primary");a.href=u.href;a.target="_blank";a.rel="noopener";tools.append(a);mstatus.textContent="Tap the link, complete linking in the bot, then refresh."}catch(e){mstatus.textContent=e.message}}));
 tools.append(btn("SHARE WEBSITE LINK",async()=>{try{await navigator.clipboard.writeText(location.origin+"/cinema");mstatus.textContent="Website link copied."}catch{mstatus.textContent=location.origin+"/cinema"}}));
 tools.append(btn("REFRESH MEMBERSHIP",async()=>{try{await refreshProfile();account()}catch(e){mstatus.textContent=e.message}}));
 tools.append(btn("SIGN OUT",async()=>{try{await api({action:"logout"});signout()}catch(e){mstatus.textContent=e.message}}));content.append(tools)
}
document.querySelectorAll("[data-mode]").forEach(b=>b.addEventListener("click",()=>{mode=b.dataset.mode;document.querySelectorAll("[data-mode]").forEach(x=>x.classList.toggle("active",x===b));$("heading").textContent=mode==="latest"?"Latest uploads":"Trending this week";load()}));
$("search").addEventListener("submit",e=>{e.preventDefault();$("query").blur();load()});$("refresh").addEventListener("click",()=>{refreshProfile().catch(()=>{});load()});$("more").addEventListener("click",()=>load(false));$("vip").addEventListener("click",plans);$("verify").addEventListener("click",verify);$("account").addEventListener("click",account);
async function initialize(){
 if(!ownerPrompt){if(await refreshProfile())load();if(new URLSearchParams(location.search).get("verification")==="expired"){history.replaceState(null,"","/cinema");toast("Verification link expired","Please verify again.",false)}return}
 $("login-kicker").textContent="PRIVATE CINEMA ACCESS";$("login-title").textContent="Owner Login";$("login-description").textContent="Enter your permanent owner passcode to continue.";
 $("auth").hidden=true;$("member-login").hidden=false;$("owner-login").open=true;$("owner-submit").disabled=true;
 try{await request("/cinema/auth",{action:"owner_reauth"});ownerReady=true;$("owner-submit").disabled=false}
 catch(e){$("auth-status").textContent="Could not lock the previous session. Refresh this page and retry."}
}
initialize().catch(e=>$("auth-status").textContent=e.message);

setInterval(()=>{if(profile&&!document.hidden)refreshProfile().catch(()=>{})},60000);
setInterval(checkNotices,10000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&profile)checkNotices()});
