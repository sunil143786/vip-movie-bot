"use strict";
const $=id=>document.getElementById(id);
const audio=$("music-audio");let version=0,mode="trending";
const languages=["Hindi","Bhojpuri","Punjabi","Tamil","Telugu","Marathi","Bengali","English"];
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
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
 audio.pause();$("music-now").hidden=true;closeYouTube();
 const iframe=document.createElement("iframe");iframe.title=video.title+" — YouTube";iframe.referrerPolicy="strict-origin-when-cross-origin";iframe.allow="autoplay; encrypted-media; picture-in-picture; fullscreen";iframe.allowFullscreen=true;
 iframe.src="https://www.youtube-nocookie.com/embed/"+video.id+"?autoplay=1";
 $("youtube-title").textContent=video.title;$("youtube-open").href="https://www.youtube.com/watch?v="+video.id;
 $("youtube-frame").append(iframe);$("youtube-now").hidden=false;$("youtube-now").scrollIntoView({behavior:"smooth",block:"start"})
}
async function getJSON(url){
 const r=await fetch(url,{credentials:"same-origin",cache:"no-store"});
 if(r.status===401){location.replace("/cinema");throw Error("Sign in to continue.")}
 const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(data.error||"Music access unavailable. Try again.");return data
}
async function loadSongs(){
 const v=++version,active=mode,query=$("music-query").value.trim(),language=$("music-language").value;
 $("music-status").textContent="Loading…";$("music-results").replaceChildren();
 try{
  if(active!=="local"){
   $("music-count").textContent=active==="trending"?"Trending music in India · YouTube":"Search official YouTube player";
   if(active==="search"&&!query&&!language){$("music-status").textContent="Enter a song, artist or movie name to search.";return}
   const data=await getJSON("/cinema/music/online?"+new URLSearchParams({mode:active,q:active==="trending"?"":query,language:active==="trending"?"":language}));
   if(v!==version)return;
   $("music-status").textContent=data.videos.length?"":"No matching videos available.";
   for(const video of data.videos){
    const card=node("article",undefined,"music-card"),disc=node("span","♫","music-disc"),info=node("div");
    info.append(node("strong",video.title),node("small",video.channel+" · YouTube"));
    const buttons=node("div",undefined,"music-buttons"),play=node("button","▶ PLAY","primary");play.addEventListener("click",()=>playYouTube(video));buttons.append(play);card.append(disc,info,buttons);$("music-results").append(card)
   }
   return
  }
  const data=await getJSON("/cinema/music/library?"+new URLSearchParams({q:query,language}));if(v!==version)return;
  $("music-count").textContent=Number(data.total).toLocaleString("en-IN")+" authorized local songs";
  setLanguages(data.languages,language);const results=$("music-results");
  $("music-status").textContent=!data.total?"No authorized local songs have been added yet. Try Trending or Search.":!data.allowed?"Complete verification or activate VIP in Cinema to listen or download local songs.":!data.tracks.length?"No matching songs.":data.matches>data.tracks.length?"Showing first "+data.tracks.length+" results. Refine your search.":"";
  for(const song of data.tracks){
   const card=node("article",undefined,"music-card"),disc=node("span","♫","music-disc"),info=node("div");
   info.append(node("strong",song.title),node("small",[song.artist,song.album,song.language].filter(Boolean).join(" · ")));
   const buttons=node("div",undefined,"music-buttons"),play=node("button","▶ PLAY","primary");
   play.disabled=!data.allowed;play.addEventListener("click",()=>{
    closeYouTube();$("music-title").textContent=song.title;$("music-artist").textContent=song.artist;$("music-now").hidden=false;
    audio.src="/cinema/music/media/"+encodeURIComponent(song.id);audio.play().catch(()=>{$("music-status").textContent="Playback could not start. Tap play on the audio player."})
   });buttons.append(play);
   if(song.download&&data.allowed){const down=node("a","↓ DOWNLOAD","secondary");down.href="/cinema/music/media/"+encodeURIComponent(song.id)+"?download=1";down.download="";buttons.append(down)}
   card.append(disc,info,buttons);results.append(card)
  }
 }catch(e){if(v===version)$("music-status").textContent=e.message}
}
for(const b of document.querySelectorAll("[data-music-mode]"))b.addEventListener("click",()=>{setMode(b.dataset.musicMode);loadSongs()});
$("music-search").addEventListener("submit",e=>{e.preventDefault();if(mode!=="local")setMode("search");loadSongs()});
$("music-language").addEventListener("change",()=>{if(mode==="local")loadSongs()});
$("youtube-close").addEventListener("click",closeYouTube);
audio.addEventListener("error",()=>{$("music-status").textContent="Audio could not be played. Check your access or try again."});
window.addEventListener("pagehide",()=>{audio.pause();closeYouTube()});setMode("trending");loadSongs();
