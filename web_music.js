"use strict";
const $=id=>document.getElementById(id);
const audio=$("music-audio");let version=0,mode="trending",requestController=null;const resultCache=new Map();
const languages=["Hindi","Bhojpuri","Punjabi","Tamil","Telugu","Marathi","Bengali","English"];
function thumbnail(video){
 const disc=node("span","♫","music-disc");
 if(typeof video.thumbnail==="string"&&/^[A-Za-z0-9_-]{11}$/.test(video.id)&&new RegExp("^https://(?:i[.]ytimg[.]com|img[.]youtube[.]com)/vi(?:_webp)?/"+video.id+"/[A-Za-z0-9_-]+[.](?:jpg|webp)$").test(video.thumbnail)){
  const img=node("img",undefined,"music-thumbnail");img.alt="";img.loading="lazy";img.decoding="async";img.referrerPolicy="no-referrer";img.addEventListener("error",()=>img.remove());disc.append(img);img.src=video.thumbnail;
 }
 return disc;
}
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
const storageKey="jkMusicState:"+$("music-shell").dataset.musicAccount;
let selected=null,lastSaved=0;
function readState(){
 try{const data=JSON.parse(localStorage.getItem(storageKey)||"null");if(data&&Date.now()-data.updated<86400000&&data.updated<=Date.now())return data}catch{}
 return null
}
function saveState(){
 try{if(selected?.type==="local"&&audio.getAttribute("src"))selected.position=Number.isFinite(audio.currentTime)?audio.currentTime:0;
 localStorage.setItem(storageKey,JSON.stringify({updated:Date.now(),mode,query:$("music-query").value.slice(0,100),language:$("music-language").value,selected}))}catch{}
}
function validSelection(s){
 return s&&typeof s.title==="string"&&typeof s.id==="string"&&((s.type==="youtube"&&/^[A-Za-z0-9_-]{11}$/.test(s.id))||(s.type==="local"&&/^[a-zA-Z0-9_-]{1,80}$/.test(s.id)))
}
function showResume(){
 $("music-resume").hidden=!validSelection(selected);
 if(validSelection(selected))$("music-resume-title").textContent="Last played: "+selected.title
}
function setSelection(s){selected=s;$("music-resume").hidden=true;saveState()}
function clearSelection(){selected=null;audio.pause();audio.removeAttribute("src");audio.onloadedmetadata=null;audio.load();clearLocalSession();$("music-now").hidden=true;closeYouTube();$("music-resume").hidden=true;saveState()}
function localSession(song){
 if(!("mediaSession" in navigator))return;
 try{
  if("MediaMetadata" in window)navigator.mediaSession.metadata=new MediaMetadata({title:song.title,artist:song.artist||"",album:"JK Music Zone"});
  navigator.mediaSession.setActionHandler("play",()=>audio.play().catch(()=>{}));
  navigator.mediaSession.setActionHandler("pause",()=>audio.pause());
  navigator.mediaSession.setActionHandler("seekto",event=>{if(Number.isFinite(event.seekTime)&&Number.isFinite(audio.duration))audio.currentTime=Math.min(audio.duration,Math.max(0,event.seekTime))})
 }catch{}
}
function clearLocalSession(){
 if(!("mediaSession" in navigator))return;
 try{navigator.mediaSession.metadata=null;for(const action of ["play","pause","seekto"])navigator.mediaSession.setActionHandler(action,null)}catch{}
}
function playLocal(song,position=0){
 if(!/^[a-zA-Z0-9_-]{1,80}$/.test(song.id))return;
 closeYouTube();audio.pause();audio.removeAttribute("src");audio.onloadedmetadata=null;
 $("music-title").textContent=song.title;$("music-artist").textContent=song.artist||"";$("music-now").hidden=false;
 setSelection({type:"local",id:song.id,title:song.title,artist:song.artist||"",position});
 audio.src="/cinema/music/media/"+encodeURIComponent(song.id);
 if(position>0)audio.onloadedmetadata=()=>{audio.onloadedmetadata=null;if(Number.isFinite(audio.duration))audio.currentTime=Math.min(position,Math.max(0,audio.duration-.1))};
 localSession(song);audio.play().catch(()=>{$("music-status").textContent="Playback could not start. Tap play on the audio player or verify access."})
}
function setLanguages(items,selected=""){
 const select=$("music-language");select.replaceChildren(new Option("All languages",""));for(const l of items)select.append(new Option(l,l));if(items.includes(selected))select.value=selected
}
function setMode(next){
 mode=next;for(const b of document.querySelectorAll("[data-music-mode]")){const active=b.dataset.musicMode===mode;b.className=active?"primary":"secondary";b.setAttribute("aria-pressed",String(active))}
 $("music-language").disabled=mode==="trending";if(mode!=="local")setLanguages(languages,$("music-language").value);
 $("music-source").textContent=mode==="local"?"Authorized local recordings only. Downloads depend on distribution permission.":"Online results and playback provided by YouTube. No MP3 downloads from YouTube.";
}
function closeYouTube(){$("youtube-frame").replaceChildren();$("youtube-now").hidden=true;$("youtube-open").removeAttribute("href")}
function playYouTube(video){
 if(!/^[A-Za-z0-9_-]{11}$/.test(video.id))return;
 audio.pause();audio.removeAttribute("src");audio.onloadedmetadata=null;$("music-now").hidden=true;clearLocalSession();closeYouTube();
 setSelection({type:"youtube",id:video.id,title:video.title,channel:video.channel||""});
 const iframe=document.createElement("iframe");iframe.title=video.title+" — YouTube";iframe.referrerPolicy="strict-origin-when-cross-origin";iframe.allow="autoplay; encrypted-media; picture-in-picture; fullscreen";iframe.allowFullscreen=true;
 iframe.src="https://www.youtube-nocookie.com/embed/"+video.id+"?autoplay=1";
 $("youtube-title").textContent=video.title;$("youtube-open").href="https://www.youtube.com/watch?v="+video.id;
 $("youtube-frame").append(iframe);$("youtube-now").hidden=false;$("youtube-now").scrollIntoView({behavior:"smooth",block:"start"})
}
async function getJSON(url,signal){
 const r=await fetch(url,{credentials:"same-origin",cache:"no-store",signal});
 if(r.status===401){location.replace("/cinema");throw Error("Sign in to continue.")}
 const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(data.error||"Music access unavailable. Try again.");return data
}
async function getOnline(url,signal){
 const cached=resultCache.get(url);if(cached&&cached.expires>Date.now())return cached.data;
 const data=await getJSON(url,signal);resultCache.set(url,{data,expires:Date.now()+60000});
 while(resultCache.size>20)resultCache.delete(resultCache.keys().next().value);
 return data
}
async function loadSongs(){
 saveState();const v=++version,active=mode,query=$("music-query").value.trim(),language=$("music-language").value;
 if(requestController)requestController.abort();requestController=new AbortController();const signal=requestController.signal;
 $("music-status").textContent="Loading…";$("music-results").replaceChildren();
 try{
  if(active!=="local"){
   $("music-count").textContent=active==="trending"?"Trending music in India · YouTube":"Search official YouTube player";
   if(active==="search"&&!query&&!language){$("music-status").textContent="Enter a song, artist or movie name to search.";return}
   const data=await getOnline("/cinema/music/online?"+new URLSearchParams({mode:active,q:active==="trending"?"":query,language:active==="trending"?"":language}),signal);
   if(v!==version)return;
   $("music-status").textContent=data.videos.length?"":"No matching videos available.";
   const fragment=document.createDocumentFragment();for(const video of data.videos){
    const card=node("article",undefined,"music-card"),disc=thumbnail(video),info=node("div");
    info.append(node("strong",video.title),node("small",video.channel+" · YouTube"));
    const buttons=node("div",undefined,"music-buttons"),play=node("button","▶ PLAY","primary");play.addEventListener("click",()=>playYouTube(video));buttons.append(play);card.append(disc,info,buttons);fragment.append(card)
   }
   $("music-results").append(fragment);return
  }
  const data=await getJSON("/cinema/music/library?"+new URLSearchParams({q:query,language}),signal);if(v!==version)return;
  $("music-count").textContent=Number(data.total).toLocaleString("en-IN")+" authorized local songs";
  setLanguages(data.languages,language);const results=$("music-results");
  $("music-status").textContent=!data.total?"No authorized local songs have been added yet. Try Trending or Search.":!data.allowed?"Complete verification or activate VIP in Cinema to listen or download local songs.":!data.tracks.length?"No matching songs.":data.matches>data.tracks.length?"Showing first "+data.tracks.length+" results. Refine your search.":"";
  for(const song of data.tracks){
   const card=node("article",undefined,"music-card"),disc=node("span","♫","music-disc"),info=node("div");
   info.append(node("strong",song.title),node("small",[song.artist,song.album,song.language].filter(Boolean).join(" · ")));
   const buttons=node("div",undefined,"music-buttons"),play=node("button","▶ PLAY","primary");
   play.disabled=!data.allowed;play.addEventListener("click",()=>playLocal(song));buttons.append(play);
   if(song.download&&data.allowed){const down=node("a","↓ DOWNLOAD","secondary");down.href="/cinema/music/media/"+encodeURIComponent(song.id)+"?download=1";down.download="";buttons.append(down)}
   card.append(disc,info,buttons);results.append(card)
  }
 }catch(e){if(v===version&&e.name!=="AbortError")$("music-status").textContent=e.message}
}
for(const b of document.querySelectorAll("[data-music-mode]"))b.addEventListener("click",()=>{setMode(b.dataset.musicMode);loadSongs()});
$("music-search").addEventListener("submit",e=>{e.preventDefault();if(mode!=="local")setMode("search");loadSongs()});
$("music-language").addEventListener("change",()=>{saveState();if(mode==="local")loadSongs()});
$("youtube-close").addEventListener("click",clearSelection);
$("music-resume-clear").addEventListener("click",clearSelection);
$("music-resume-play").addEventListener("click",()=>{if(!validSelection(selected))return;if(selected.type==="youtube")playYouTube(selected);else playLocal(selected,Number(selected.position)||0)});
$("music-query").addEventListener("input",saveState);
audio.addEventListener("timeupdate",()=>{if(Date.now()-lastSaved>5000){lastSaved=Date.now();saveState()}});
audio.addEventListener("pause",saveState);
audio.addEventListener("error",()=>{$("music-status").textContent="Audio could not be played. Check your access or try again."});
window.addEventListener("pagehide",()=>{saveState();if(selected?.type==="youtube"){closeYouTube();showResume()}});
document.addEventListener("visibilitychange",()=>{if(document.hidden)saveState()});
const saved=readState();if(saved){
 if(["trending","search","local"].includes(saved.mode))mode=saved.mode;
 if(typeof saved.query==="string")$("music-query").value=saved.query.slice(0,100);
 if(validSelection(saved.selected))selected=saved.selected;
 if(typeof saved.language==="string"&&saved.language.length<=50)setLanguages([...new Set([...languages,saved.language])],saved.language);
}
setMode(mode);showResume();loadSongs();
