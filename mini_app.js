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
    const get=document.createElement("button");get.className="get";get.type="button";get.textContent="GET FILE →";
    get.addEventListener("click",()=>{if(allowance===0){openBot("premium");return;}openBot("mini_"+item.id);});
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
el("vip").addEventListener("click",()=>openBot("premium"));
if(tg){tg.ready();tg.expand();}
load();