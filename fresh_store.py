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
        self.deletes.create_index("due")
        self.state.update_one({"_id":"settings"},{"$setOnInsert":{"auto_index":True}},upsert=True)

    def add_channel(self,cid,title,access="free"):
        self.channels.update_one({"_id":int(cid)},{"$set":{"title":str(title)[:200],"active":True,"access":access}},upsert=True)

    def remove_channel(self,cid):
        self.channels.update_one({"_id":int(cid)},{"$set":{"active":False}})

    def active_channel(self,cid):
        if not self.state.find_one({"_id":"settings","auto_index":True}):
            return None
        return self.channels.find_one({"_id":int(cid),"active":True})

    def write(self,values,channel=None):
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
        ops=[UpdateOne({"_id":r["_id"],"unique_file_id":r["unique_file_id"]},{"$setOnInsert":r},upsert=True) for r in docs.values()]
        result=self.files.bulk_write(ops,ordered=False)
        if not result.acknowledged:raise RuntimeError("Unacknowledged catalogue write")
        return list(result.upserted_ids.values())

    def search(self,query,offset=0,selections=None):
        match=mongo_filter("all",query,selections or {},True)
        if not match: return [],0
        total=self.files.count_documents(match,maxTimeMS=5000)
        rows=list(self.files.find(match,{"name":1,"access":1,"file_size":1}).sort("_id",-1).skip(offset).limit(8).max_time_ms(5000))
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
