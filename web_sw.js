self.addEventListener("install",()=>self.skipWaiting());
self.addEventListener("activate",e=>e.waitUntil(self.clients.claim()));
self.addEventListener("push",event=>{
 let data;try{data=event.data.json()}catch{return}
 if(data.kind!=="new_upload")return;
 event.waitUntil(self.registration.showNotification("JK Cinema Club",{body:"New movies or series files have been added. Open JK Cinema to explore.",icon:"/cinema/icon-192.png",badge:"/cinema/icon-192.png",tag:"jk-cinema-new-upload",renotify:true}));
});
self.addEventListener("notificationclick",event=>{
 event.notification.close();
 event.waitUntil((async()=>{const tabs=await self.clients.matchAll({type:"window",includeUncontrolled:true});const url=new URL("/cinema",self.location.origin).href;
 for(const tab of tabs){if(new URL(tab.url).origin===self.location.origin&&new URL(tab.url).pathname.startsWith("/cinema")){await tab.navigate(url);return tab.focus()}}
 return self.clients.openWindow(url)})());
});
