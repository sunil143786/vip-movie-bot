"use strict";
const tg=window.Telegram?.WebApp;
const el=id=>document.getElementById(id);
const labels={latest:"Latest uploads",trending:"Trending this week",saved:"Your saved files"};
let mode="latest",offset=0,bot="",busy=false,controller=null,version=0,allowance=null;
const status=el("status"),results=el("results"),more=el("more"),query=el("query");
function openBot(payload){
    if(!tg?.openTelegramLink||!bot)return;
    tg.openTelegramLink("https://t.me/"+bot+"?start="+payload);
}
const modal=el("modal"),mc=el("modal-content"),ms=el("modal-status");
function show(title){el("modal-title").textContent=title;mc.replaceChildren();ms.textContent="";if(!modal.open)modal.showModal()}
function addText(text){const p=document.createElement("p");p.textContent=text;mc.append(p)}
function actionBtn(label,fn){const b=document.createElement("button");b.type="button";b.className="modal-action";b.textContent=label;b.addEventListener("click",fn);mc.append(b);return b}
async function action(data){
 const r=await fetch("/app/api/action",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({initData:tg.initData,...data}),cache:"no-store"});
 const value=await r.json();if(!r.ok){const err=new Error(value.error||"Request failed.");err.code=value.code;err.links=value.links;throw err}return value
}
function safeLink(value,host){try{const u=new URL(value);return u.protocol==="https:"&&host.includes(u.hostname)?u.href:null}catch{return null}}
function launch(url){if(tg?.openLink)tg.openLink(url);else window.open(url,"_blank","noopener")}
async function verification(){
 show("Free verification");addText("Verify once to unlock eligible free downloads. VIP members skip verification.");
 const b=actionBtn("START VERIFICATION",async()=>{b.disabled=true;try{const r=await action({action:"verify"});if(r.ok){ms.textContent="Access already verified.";return}const url=safeLink(r.url,["softurl.in","www.softurl.in"]);if(!url)throw new Error("Invalid link.");b.textContent="OPEN VERIFICATION →";b.disabled=false;b.replaceWith(actionBtn("OPEN VERIFICATION →",()=>launch(url)));launch(url)}catch(e){ms.textContent=e.message;b.disabled=false}})
}
async function plans(){
 show("VIP membership");addText("Unlimited files • Skip verification • One membership for the app and bot");
 try{const r=await action({action:"plans"});for(const p of r.plans){
 const row=document.createElement("div");row.className="plan";const box=document.createElement("div"),title=document.createElement("strong"),price=document.createElement("small");
 title.textContent=p.label;price.textContent=p.days+" days • ⭐ "+p.price;box.append(title,price);
 const b=document.createElement("button");b.textContent="BUY VIP";b.type="button";b.addEventListener("click",async()=>{b.disabled=true;try{const r=await action({action:"invoice",plan:p.id});const url=safeLink(r.invoice,["t.me"]);if(!url)throw new Error("Invalid invoice.");
 tg.openInvoice(url,result=>{ms.textContent=result==="paid"?"Payment received. Checking server confirmation…":result==="pending"?"Payment pending. Refresh membership later.":"Payment "+result+".";if(result==="paid"||result==="pending"){load();setTimeout(()=>load(),2500)}b.disabled=false});
 }catch(e){ms.textContent=e.message;b.disabled=false}});row.append(box,b);mc.append(row)}
 }catch(e){ms.textContent=e.message}
}
async function getFile(item,get){
 if(allowance===0){plans();return}
 get.disabled=true;get.textContent="PREPARING…";
 try{const r=await action({action:"download",id:item.id});const url=new URL(r.url);if(url.origin!==location.origin||!/^\/download\/[A-Za-z0-9_-]{43}$/.test(url.pathname))throw new Error("Invalid download link.");
  get.textContent="OPEN DOWNLOAD";get.disabled=false;get.dataset.link=url.href;launch(url.href);if(allowance!==null){allowance=Math.max(0,allowance-1);el("quota").textContent=allowance+" of 15 files left today";el("meter-fill").style.width=(allowance/15*100)+"%";}
 }catch(e){get.textContent="DOWNLOAD ↓";get.disabled=false;status.textContent=e.message;if(e.code==="verify")verification();else if(e.code==="limit")plans();else if(e.code==="join"){
 show("Join required channels");for(const link of e.links||[]){const url=safeLink(link,["t.me"]);if(url)actionBtn("JOIN CHANNEL →",()=>tg.openTelegramLink(url))}addText("Join, close this window and tap Download again.");
 }}
}
function sizeLabel(size){
    if(!size)return "Size unavailable";
    const gb=size/1073741824;
    return gb>=1?gb.toFixed(2)+" GB":(size/1048576).toFixed(1)+" MB";
}
function card(item){
    const row=document.createElement("article");row.className="card";
    const tile=document.createElement("div");tile.className="tile";tile.textContent="▸";tile.setAttribute("aria-hidden","true");
    const itemBox=document.createElement("div");itemBox.className="item";
    const name=document.createElement("h3");name.textContent=item.title;
    const meta=document.createElement("p");meta.textContent=sizeLabel(item.size)+" • "+(item.kind==="video"?"Video":"Media file");
    itemBox.append(name,meta);
    const get=document.createElement("button");get.className="get";get.type="button";get.textContent="DOWNLOAD ↓";
    get.addEventListener("click",()=>{if(get.dataset.link){launch(get.dataset.link);return;}getFile(item,get);});
    if(allowance===0)get.textContent="GET VIP →";
    row.append(tile,itemBox,get);return row;
}
async function load(reset=true){
    if(!tg?.initData){status.textContent="Open JK Cinema from the Telegram bot /start menu.";return;}
    if(!reset&&busy)return;
    if(controller)controller.abort();
    controller=new AbortController();const requestVersion=++version;
    if(reset){offset=0;results.replaceChildren();}
    busy=true;more.hidden=true;status.textContent="Loading catalogue…";
    try{
        const reply=await fetch("/app/api/catalogue",{method:"POST",headers:{"Content-Type":"application/json"},
            body:JSON.stringify({initData:tg.initData,mode,q:query.value.trim(),offset}),signal:controller.signal,cache:"no-store"});
        const data=await reply.json();
        if(requestVersion!==version)return;
        if(!reply.ok)throw new Error(data.error||"Catalogue unavailable.");
        if(!/^[A-Za-z0-9_]{5,32}$/.test(data.bot))throw new Error("Bot unavailable.");
        bot=data.bot;allowance=data.remaining;
        el("quota").textContent=data.unlimited?"Unlimited file access":data.remaining+" of "+data.limit+" files left today";
        el("meter-fill").style.width=(data.unlimited?100:data.remaining/data.limit*100)+"%";
        el("vip").textContent=data.vip?"◆ VIP ACTIVE":"◆ GET VIP";
        if(data.items.length){const fragment=document.createDocumentFragment();data.items.forEach(item=>fragment.append(card(item)));results.append(fragment);}
        status.textContent=results.children.length?"":mode==="saved"?"Your watchlist is empty. Save files in the bot to see them here.":"No matching files found.";
        more.hidden=!data.more;
        offset+=data.items.length;
    }catch(err){if(err.name!=="AbortError"&&requestVersion===version)status.textContent=err.message||"Connection unavailable. Try Refresh.";}
    finally{if(requestVersion===version)busy=false;}
}
document.querySelectorAll("[data-mode]").forEach(button=>button.addEventListener("click",()=>{
    mode=button.dataset.mode;document.querySelectorAll("[data-mode]").forEach(b=>{b.classList.toggle("active",b===button);b.setAttribute("aria-pressed",String(b===button));});
    el("heading").textContent=labels[mode];load();
}));
el("search").addEventListener("submit",e=>{e.preventDefault();query.blur();load();});
el("refresh").addEventListener("click",()=>load());
el("more").addEventListener("click",()=>load(false));
el("vip").addEventListener("click",plans);
el("verify").addEventListener("click",verification);
el("modal-close").addEventListener("click",()=>modal.close());
if(tg){tg.ready();tg.expand();}
load();