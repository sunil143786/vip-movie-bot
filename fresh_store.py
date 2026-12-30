"""Fresh MongoDB-only bot data; never opens a PostgreSQL connection."""
import os
import re
import time
from mongo_catalog import collection as original_collection, FIELDS, file_id, is_mongo_id, mongo_filter

class Store:
    def __init__(self):
        name=os.getenv("MONGODB_NEW_DB_NAME","jk_movies_new").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}",name):
            raise ValueError("Invalid MONGODB_NEW_DB_NAME")
        token=os.environ["BOT_TOKEN"].split(":",1)[0]
        self.db=original_collection().database.client[name]
        self.files=self.db["files_"+token]
        self.members=self.db["members_"+token]
        self.users=self.db["users_"+token]
        self.channels=self.db["channels_"+token]
        self.state=self.db["state_"+token]
        self.deletes=self.db["deletes_"+token]

    def setup(self):
        self.db.command("ping")
        self.files.create_index("unique_file_id",unique=True)
        self.files.create_index("source_channel")
        self.files.create_index([("live_uploaded_at",-1),("indexed_at",-1),("_id",-1)])
        self.deletes.create_index("due")
        self.state.update_one({"_id":"settings"},{"$setOnInsert":{"auto_index":True}},upsert=True)

    def add_channel(self,cid,title,access="free"):
        self.channels.update_one({"_id":int(cid)},{"$set":{"title":str(title)[:200],"active":True,"access":access}},upsert=True)

    def remove_channel(self,cid):
        self.channels.update_one({"_id":int(cid)},{"$set":{"active":False}})

    def active_channel(self,cid):
        if (self.state.find_one({"_id":"settings"},{"auto_index":1}) or {}).get("auto_index",True) is False:
            return None
        return self.channels.find_one({"_id":int(cid),"active":True})

    def record_auto_index(self,cid,status):
        self.channels.update_one({"_id":int(cid),"active":True},{"$set":{"last_auto_at":int(time.time()),"last_auto_status":status}})

    def write(self,values,channel=None,live_uploaded_at=None):
        from pymongo import UpdateOne
        docs={}
        for value in values:
            row=dict(zip(FIELDS,value,strict=True))
            unique=row["unique_file_id"]
            if not isinstance(unique,str) or not unique or not row["file_id"] or not row["name"]:
                raise ValueError("Missing file metadata")
            if row["kind"] not in ("video","document") or row["access"] not in ("free","vip"):
                raise ValueError("Invalid access or media type")
            row["name"]=str(row["name"])[:500]
            row["description"]=str(row["description"] or "")[:4096]
            row["search_text"]=row["name"]+" "+row["description"]
            row["indexed_at"]=int(time.time())
            row["_id"]=file_id(unique)
            if channel is not None: row["source_channel"]=int(channel)
            docs.setdefault(unique,row)
        if not docs:return []
        # Reposts refresh recency on the same record, without duplicate files
        # or changing the existing source, access or file metadata.
        ops=[]
        for r in docs.values():
            update={"$setOnInsert":r}
            if live_uploaded_at is not None:
                update["$max"]={"live_uploaded_at":int(live_uploaded_at)}
            ops.append(UpdateOne({"_id":r["_id"],"unique_file_id":r["unique_file_id"]},update,upsert=True))
        result=self.files.bulk_write(ops,ordered=False)
        if not result.acknowledged:raise RuntimeError("Unacknowledged catalogue write")
        return list(result.upserted_ids.values())

    def search(self,query,offset=0,selections=None):
        match=mongo_filter("all",query,selections or {},True)
        if not match: return [],0
        total=self.files.count_documents(match,maxTimeMS=5000)
        # Sort the complete match set before pagination. Old records do not
        # need any migrations or rewrites: the keys come from actual filenames.
        def capture(pattern):
            return {"$regexFind":{"input":{"$ifNull":["$name",""]},"regex":pattern,"options":"i"}}
        pipeline=[
            {"$match":match},
            {"$project":{"name":1,"access":1,"file_size":1}},
            {"$set":{
                "_episode_match":capture(r"(?:^|[^a-z0-9])s[ ._-]*\d{1,4}[ ._-]*e(?:p(?:isode)?)?[ ._:-]*(\d{1,6})(?!\d)|(?:^|[^a-z0-9])(?:episode|ep|e)[ ._:#-]*(\d{1,6})(?!\d)|(?:^|[^a-z0-9])\d{1,3}x(\d{1,6})(?!\d)"),
                "_season_match":capture(r"(?:^|[^a-z0-9])(?:season|s)[ ._:#-]*(\d{1,4})(?!\d)|(?:^|[^a-z0-9])(\d{1,3})x\d{1,6}(?!\d)")
            }},
            {"$set":{
                "_episode":{"$convert":{"input":{"$arrayElemAt":[{"$filter":{"input":{"$ifNull":["$_episode_match.captures",[]]},"as":"n","cond":{"$ne":["$n",None]}}},0]},"to":"int","onError":None,"onNull":None}},
                "_season":{"$convert":{"input":{"$arrayElemAt":[{"$filter":{"input":{"$ifNull":["$_season_match.captures",[]]},"as":"n","cond":{"$ne":["$n",None]}}},0]},"to":"int","onError":1,"onNull":1}}
            }},
            {"$set":{"_plain":{"$cond":[{"$eq":["$_episode",None]},1,0]},"_season":{"$cond":[{"$eq":["$_episode",None]},0,"$_season"]}}},
            {"$sort":{"_plain":1,"_season":-1,"_episode":-1,"_id":-1}},
            {"$skip":max(0,int(offset))},{"$limit":8},
            {"$project":{"name":1,"access":1,"file_size":1}}
        ]
        rows=list(self.files.aggregate(pipeline,maxTimeMS=5000,allowDiskUse=True))
        return rows,total

    def get_file(self,ident):
        return self.files.find_one({"_id":ident},max_time_ms=5000) if is_mongo_id(ident) else None

    def touch(self,uid):
        self.users.update_one({"_id":uid},{"$setOnInsert":{"joined":int(time.time())}},upsert=True)

    def active_vip(self,uid):
        return bool(self.members.find_one({"_id":uid,"expiry":{"$gt":int(time.time())}},max_time_ms=5000))

    def grant(self,uid,days):
        if not 1<=days<=3650: raise ValueError("Days must be 1–3650")
        now=int(time.time())
        self.members.update_one({"_id":uid},[{"$set":{"expiry":{"$add":[{"$max":[{"$ifNull":["$expiry",0]},now]},days*86400]}}}],upsert=True)

    def revoke(self,uid):
        self.members.update_one({"_id":uid},{"$set":{"expiry":0}},upsert=True)

    def new_job(self,channel,first,last,job,transport,access):
        self.state.replace_one({"_id":"index"},{"_id":"index","channel":str(channel),"next_id":first,"last_id":last,"job_key":job,"transport":transport,"access":access,"resume_enabled":True,"paused":False},upsert=True)

    def claim_resume(self,old,job,transport,automatic):
        from pymongo import ReturnDocument
        selector={"_id":"index","job_key":old["job_key"],"$expr":{"$lte":["$next_id","$last_id"]}}
        if automatic:selector.update(resume_enabled=True,paused=False)
        else:selector.update(resume_enabled=old.get("resume_enabled",False),paused=old.get("paused",False))
        return self.state.find_one_and_update(selector,{"$set":{"job_key":job,"transport":transport,"resume_enabled":True,"paused":False}},return_document=ReturnDocument.AFTER)

    def job(self):
        return self.state.find_one({"_id":"index"})

    def recover_reported_checkpoint(self):
        # One-time repair of the exact interrupted job reported by the owner.
        # Never reactivate other jobs or a later explicit pause/cancel.
        self.state.update_one({"_id":"index","channel":"-1002101778109","next_id":1501,
            "last_id":861475,"paused":True,"resume_enabled":False,"owner_control":{"$exists":False},
            "reported_recovery":{"$exists":False}},
            {"$set":{"resume_enabled":True,"paused":False,"reported_recovery":True}})

    def record_index_failure(self,job,reason):
        self.state.update_one({"_id":"index","job_key":job,"resume_enabled":True,"paused":False},
            {"$set":{"last_error":str(reason)[:160]}})

    def set_job_control(self,job,paused):
        self.state.update_one({"_id":"index","job_key":job},{"$set":{"resume_enabled":False,"paused":bool(paused),"owner_control":True}})

    def schedule_delete(self,chat,mid,due,kind="group"):
        self.deletes.update_one({"_id":f"{chat}:{mid}"},{"$set":{"chat":chat,"mid":mid,"due":due,"kind":kind}},upsert=True)

    def history_state(self,query,args=()):
        """Only the explicitly permitted operations of the existing history worker."""
        prefix={"_id":"index"}
        if query=="SELECT id FROM index_checkpoint WHERE id=1 AND job_key=%s":
            return [(1,)] if self.state.find_one({**prefix,"job_key":args[0]}) else []
        if query=="UPDATE index_checkpoint SET next_id=%s WHERE id=1 AND job_key=%s RETURNING id":
            r=self.state.update_one({**prefix,"job_key":args[1]},{"$max":{"next_id":int(args[0])},"$unset":{"last_error":""}})
            return [(1,)] if r.matched_count else []
        if query in ("UPDATE index_checkpoint SET resume_enabled=FALSE,paused=FALSE WHERE id=1 AND job_key=%s","UPDATE index_checkpoint SET resume_enabled=FALSE,paused=TRUE WHERE id=1 AND job_key=%s"):
            self.set_job_control(args[0],"paused=TRUE" in query)
            return []
        if query=="SELECT paused FROM index_checkpoint WHERE id=1 AND job_key=%s":
            r=self.state.find_one({**prefix,"job_key":args[0]})
            return [(bool(r.get("paused")),)] if r else []
        if query=="INSERT INTO pending_deletes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING":
            self.schedule_delete(*args)
            return []
        raise ValueError("Unknown history state operation")

# Shared, catalogue-only fuzzy search: no new indexes or external AI API.
def spelling_candidates(files,query,group=False):
    from difflib import SequenceMatcher
    from search_filters import _one_typo,_collapse_repeats
    terms=re.findall(r"[^\W_]+",str(query).casefold())
    compact="".join(terms)
    if not 3<=len(compact)<=75 or len(terms)>6 or not any(w.isalpha() for w in terms):return None,[]
    anchors=[]
    for word in sorted((w for w in terms if w.isalpha() and len(w)>=3),key=len,reverse=True)[:3]:
        for w in dict.fromkeys((word,_collapse_repeats(word))):
            anchors.extend(w[i:i+3] for i in range(max(0,len(w)-2)))
            if 3<=len(w)<=5:
                anchors.extend(w[i:i+2] for i in range(len(w)-1))
                anchors.extend(w[i]+w[i+2] for i in range(len(w)-2))
                anchors.extend(w[i+1]+w[i] for i in range(len(w)-1))
    repeated=len(terms)==1 and terms[0].isalpha() and len(set(terms[0]))==1
    if repeated:anchors=[terms[0][0]*3]
    anchors=list(dict.fromkeys(anchors))[:24]
    if not anchors:return None,[]
    pattern="(?:"+"|".join(re.escape(x) for x in anchors)+")"
    match={"$and":[mongo_filter("all","",{},True),{"name":{"$regex":pattern,"$options":"i"}}]}
    names=[]
    # Search a specific phrase with one typo before the broad trigram sample.
    if 3<=len(terms)<=6:
        def flexible(word):
            return "".join(re.escape(ch)+("{1,3}" if ch.isalpha() else "") for ch in _collapse_repeats(word))
        variants=[]
        for missing in range(len(terms)):
            if terms[missing].isdigit():continue
            parts=[r"[^\W_]{1,32}" if i==missing else flexible(word) for i,word in enumerate(terms)]
            variants.append(r"[\W_]+".join(parts))
        if variants:
            phrase=r"(?<![A-Za-z0-9])(?:"+ "|".join(variants)+r")(?=[^A-Za-z0-9]|$)"
            targeted={"$and":[mongo_filter("all","",{},True),{"name":{"$regex":phrase,"$options":"i"}}]}
            try:
                names=[str(r.get("name","")) for r in files.find(targeted,{"name":1,"_id":0}).limit(180).max_time_ms(2500)]
            except Exception:pass
    if not names:
        try:
            names=[str(r.get("name","")) for r in files.find(match,{"name":1,"_id":0}).limit(350).max_time_ms(1800)]
        except Exception:return None,[]
    if repeated:
        target=terms[0][0]*3
        return (target,[target]) if any(target in re.findall(r"[^\W_]+",n.casefold()) for n in names) else (None,[])
    numbers=re.findall(r"\d+",compact)
    scores={};seen=set()
    metadata={"hindi","english","tamil","telugu","dual","audio","mkv","mp4","web","dl","rip","bluray","hdrip","x264","x265","hevc","movie","series","uncut","org","720p","1080p","480p"}
    for name in names:
        words=re.findall(r"[^\W_]+",name[:350].casefold())[:24]
        for start in range(min(12,len(words))):
            for length in range(max(1,len(terms)-1),len(terms)+2):
                seq=words[start:start+length]
                if len(seq)!=length or all(w in metadata for w in seq):continue
                phrase=" ".join(seq);candidate="".join(seq)
                if phrase in seen:continue
                seen.add(phrase)
                if numbers!=re.findall(r"\d+",candidate):continue
                if abs(len(compact)-len(candidate))>max(2,len(compact)//3):continue
                single=_one_typo(compact,candidate)
                if len(compact)<=4 and not single:continue
                raw=SequenceMatcher(None,compact,candidate,autojunk=False).ratio()
                reduced=SequenceMatcher(None,_collapse_repeats(compact),_collapse_repeats(candidate),autojunk=False).ratio()-0.02
                score=max(raw,reduced,0.80 if single else 0)
                if score>=(0.79 if group else 0.75):scores[phrase]=score
    ranked=[];keys=set()
    for phrase in sorted(scores,key=lambda p:(-scores[p],abs(len(p)-len(query)),p)):
        key=_collapse_repeats(phrase.replace(" ",""))
        if key not in keys:keys.add(key);ranked.append(phrase)
    if not ranked:return None,[]
    best=ranked[0]
    confident=scores[best]>=(0.80 if len(compact)>=5 else 0.86) and (len(ranked)==1 or scores[best]-scores[ranked[1]]>=0.06)
    return (best if confident else None),ranked[:3]
