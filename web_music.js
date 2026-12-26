"use strict";
const $=id=>document.getElementById(id);
const audio=$("music-audio");let version=0;
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
async function loadSongs(){
 const v=++version,query=$("music-query").value.trim(),language=$("music-language").value;
 $("music-status").textContent="Loading…";
 try{
  const r=await fetch("/cinema/music/library?"+new URLSearchParams({q:query,language}),{credentials:"same-origin",cache:"no-store"});
  if(r.status===401){location.replace("/cinema");return}
  if(!r.ok)throw Error("Music access unavailable. Return to Cinema and try again.");
  const data=await r.json();if(v!==version)return;
  $("music-count").textContent=Number(data.total).toLocaleString("en-IN")+" songs in library";
  const select=$("music-language");select.replaceChildren(new Option("All languages",""));for(const l of data.languages)select.append(new Option(l,l));select.value=language;
  const results=$("music-results");results.replaceChildren();
  $("music-status").textContent=!data.total?"No songs available yet. The authorized music library has not been added.":!data.allowed?"Complete verification or activate VIP in Cinema to listen or download.":!data.tracks.length?"No matching songs.":data.matches>data.tracks.length?"Showing first "+data.tracks.length+" results. Refine your search.":"";
  for(const song of data.tracks){
   const card=node("article",undefined,"music-card"),disc=node("span","♫","music-disc"),info=node("div");
   info.append(node("strong",song.title),node("small",[song.artist,song.album,song.language].filter(Boolean).join(" · ")));
   const buttons=node("div",undefined,"music-buttons"),play=node("button","▶ PLAY","primary");
   play.disabled=!data.allowed;play.addEventListener("click",()=>{
    $("music-title").textContent=song.title;$("music-artist").textContent=song.artist;$("music-now").hidden=false;
    audio.src="/cinema/music/media/"+encodeURIComponent(song.id);audio.play().catch(()=>{$("music-status").textContent="Playback could not start. Tap play on the audio player."})
   });buttons.append(play);
   if(song.download&&data.allowed){const down=node("a","↓ DOWNLOAD","secondary");down.href="/cinema/music/media/"+encodeURIComponent(song.id)+"?download=1";down.download="";buttons.append(down)}
   card.append(disc,info,buttons);results.append(card)
  }
 }catch(e){if(v===version)$("music-status").textContent=e.message}
}
$("music-search").addEventListener("submit",e=>{e.preventDefault();loadSongs()});$("music-language").addEventListener("change",loadSongs);
audio.addEventListener("error",()=>{$("music-status").textContent="Audio could not be played. Check your access or try again."});
window.addEventListener("pagehide",()=>audio.pause());loadSongs();
