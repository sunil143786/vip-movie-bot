"""Fresh MongoDB-only bot data; never opens a PostgreSQL connection."""
import os
import hashlib
import logging
import re
import time
from mongo_catalog import collection as original_collection, FIELDS, file_id, is_mongo_id, mongo_filter

# The retired cluster is frozen; all newly indexed files belong to DB2.
RECENT_SORT = [("live_uploaded_at",-1),("indexed_at",-1),("_id",-1)]
NEW_INDEX_SORT = [("indexed_at",-1),("_id",-1)]

def _sort_key(row, spec):
    # All catalogue sort fields are numeric IDs, counters, or timestamps.
    # Keep 18-digit IDs as integers, not floats.
    return tuple((0 if row.get(k) is None else 1, row.get(k) or 0)
                 if d == 1 else (1 if row.get(k) is None else 0, -(row.get(k) or 0))
                 for k, d in spec)


class SplitCursor:
    """Two bounded server-side cursors, merged before pagination."""
    def __init__(self, collections, query, projection):
        self.collections = collections
        self.query = query
        self.projection = projection
        self.spec = []
        self.offset = 0
        self.cap = 0
        self.timeout = 5000

    def sort(self, key, direction=None):
        self.spec = [(key, direction or 1)] if isinstance(key, str) else list(key)
        return self

    def skip(self, n):
        self.offset = max(0, int(n))
        return self

    def limit(self, n):
        self.cap = max(0, int(n))
        return self

    def max_time_ms(self, n):
        self.timeout = int(n)
        return self

    def __iter__(self):
        from heapq import merge
        from itertools import chain, islice
        projection = self.projection
        extra = set()
        if isinstance(projection, dict) and any(projection.values()):
            projection = dict(projection)
            for key, _ in self.spec:
                if key not in projection and key != "_id":
                    projection[key] = 1
                    extra.add(key)
        # Latest uploads must include batch-indexed files (which have no
        # live_uploaded_at). DB2 is the active index, so page it first.
        # Keep the existing indexed order on the full, read-only legacy DB.
        latest = self.spec == RECENT_SORT or self.spec == [("indexed_at",-1)]
        cursors = []
        try:
            for i, col in enumerate(self.collections):
                cur = col.find(self.query, projection).max_time_ms(self.timeout)
                if self.spec:
                    cur = cur.sort((NEW_INDEX_SORT if i == 0 else RECENT_SORT) if latest else self.spec)
                if self.cap:
                    cur = cur.limit(self.offset + self.cap)
                cursors.append(cur)
            ordered = merge(*cursors, key=lambda row: _sort_key(row, self.spec)) if self.spec and not latest else chain(*cursors)
            for row in islice(ordered, self.offset, self.offset + self.cap if self.cap else None):
                if extra:
                    row = {k: v for k, v in row.items() if k not in extra}
                yield row
        finally:
            for cursor in cursors:
                cursor.close()


class SplitCatalogue:
    """Read both catalogue clusters. Never mutate the retired catalogue."""
    def __init__(self, old, new):
        self.old = old
        self.new = new
        self.name = old.name
        self.collections = (new, old)

    def create_index(self, *args, **kwargs):
        return self.new.create_index(*args, **kwargs)

    def count_documents(self, *args, **kwargs):
        return sum(c.count_documents(*args, **kwargs) for c in self.collections)

    def estimated_document_count(self, *args, **kwargs):
        return sum(c.estimated_document_count(*args, **kwargs) for c in self.collections)

    def find(self, query, projection=None):
        return SplitCursor(self.collections, query, projection)

    def find_one(self, *args, **kwargs):
        for c in self.collections:
            doc = c.find_one(*args, **kwargs)
            if doc is not None:
                return doc
        return None

    def exclude_old(self, rows):
        # Fail closed if the legacy lookup fails; do not duplicate files.
        ids = [r["_id"] for r in rows]
        uids = [r["unique_file_id"] for r in rows]
        seen = set()
        by_id = {r["_id"]: r["unique_file_id"] for r in rows}
        for r in self.old.find({"$or": [{"_id": {"$in": ids}},
                                         {"unique_file_id": {"$in": uids}}]},
                               {"unique_file_id": 1}).max_time_ms(5000):
            uid = r.get("unique_file_id")
            if r["_id"] in by_id and uid != by_id[r["_id"]]:
                raise RuntimeError("Catalogue ID collision with retired database")
            seen.add(uid)
        return [r for r in rows if r["unique_file_id"] not in seen]

    def bulk_write(self, *args, **kwargs):
        return self.new.bulk_write(*args, **kwargs)

    def update_one(self, selector, update, **kwargs):
        # View counters for old files are intentionally frozen with DB1.
        return self.new.update_one(selector, update, **kwargs)

    def aggregate(self, pipeline, **kwargs):
        from heapq import merge
        from itertools import islice
        import random
        if pipeline and "$sample" in pipeline[0]:
            # Surprise requests currently select a single random file.
            options = [r for c in self.collections for r in c.aggregate(pipeline, **kwargs)]
            return random.sample(options, min(pipeline[0]["$sample"]["size"], len(options)))
        sort_idx = next((i for i, stage in enumerate(pipeline) if "$sort" in stage), None)
        if sort_idx is None:
            raise ValueError("Unsupported cross-cluster aggregation")
        spec = list(pipeline[sort_idx]["$sort"].items())
        tail = pipeline[sort_idx + 1:]
        offset = next((s["$skip"] for s in tail if "$skip" in s), 0)
        limit = next((s["$limit"] for s in tail if "$limit" in s), None)
        if limit is None or any(not set(s) <= {"$skip", "$limit", "$project"} for s in tail):
            raise ValueError("Unsupported cross-cluster aggregation pagination")
        projection = next((s["$project"] for s in reversed(tail) if "$project" in s), None)
        bounded = pipeline[:sort_idx + 1] + [{"$limit": offset + limit}]
        cursors = []
        try:
            for c in self.collections:
                cursors.append(c.aggregate(bounded, **kwargs))
            ordered = merge(*cursors, key=lambda row: _sort_key(row, spec))
            rows = list(islice(ordered, offset, offset + limit))
            if projection:
                rows = [{k: v for k, v in row.items() if projection.get(k, k == "_id")} for row in rows]
            return rows
        finally:
            for cursor in cursors:
                cursor.close()


def migrate_metadata(old_db, new_db, token, source_key):
    """One-time, resumable copy of bot metadata; DB1 is strictly read-only."""
    from pymongo import UpdateOne
    marker = new_db["migration_" + token]
    marker_id = "metadata_v1"
    completed = marker.find_one({"_id": marker_id})
    if completed:
        if completed.get("source") != source_key:
            raise RuntimeError("Secondary metadata belongs to a different source")
        return
    suffix = "_" + token
    excluded = {"files" + suffix, "catalogue" + suffix, "migration" + suffix}
    copied = 0
    for name in sorted(old_db.list_collection_names()):
        if not name.endswith(suffix) or name in excluded:
            continue
        source = old_db[name]
        target = new_db[name]
        batch = []
        cursor = source.find({}).batch_size(200).max_time_ms(30000)
        try:
            for row in cursor:
                # Preserve the existing DB2 document if a previous attempt
                # was interrupted. Never overwrite newer account/VIP data.
                batch.append(UpdateOne({"_id": row["_id"]},
                    {"$setOnInsert": row}, upsert=True))
                if len(batch) >= 200:
                    result = target.bulk_write(batch, ordered=False)
                    if not result.acknowledged:
                        raise RuntimeError("Metadata migration not acknowledged")
                    copied += len(batch)
                    batch = []
            if batch:
                result = target.bulk_write(batch, ordered=False)
                if not result.acknowledged:
                    raise RuntimeError("Metadata migration not acknowledged")
                copied += len(batch)
        finally:
            cursor.close()
    # No marker until every collection has been copied. Restart is safe.
    marker.update_one({"_id": marker_id}, {"$setOnInsert": {
        "source": source_key, "completed_at": int(time.time())}}, upsert=True)
    logging.getLogger(__name__).info("Metadata migration complete (%d records); old catalogue preserved", copied)


class Store:
    def __init__(self):
        name=os.getenv("MONGODB_NEW_DB_NAME","jk_movies_new").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}",name):
            raise ValueError("Invalid MONGODB_NEW_DB_NAME")
        token=os.environ["BOT_TOKEN"].split(":",1)[0]
        self.legacy_db=original_collection().database.client[name]
        self.db=self.legacy_db
        self.files=self.legacy_db["files_"+token]
        # DB1 may have reached its space quota. All mutable metadata and
        # all new file indexing must use DB2 when it is configured.
        uri2=os.getenv("DATABASE_URI2","").strip()
        alternate=os.getenv("MONGODB_URI2","").strip()
        if uri2 and alternate and uri2!=alternate:
            raise ValueError("Conflicting secondary MongoDB configuration")
        uri2=uri2 or alternate
        self.secondary_db=None
        if uri2:
            from pymongo import MongoClient
            from urllib.parse import urlsplit
            original=os.environ["MONGODB_URI"].strip()
            if not uri2.startswith(("mongodb://","mongodb+srv://")) or urlsplit(uri2).hostname==urlsplit(original).hostname:
                raise ValueError("Secondary MongoDB must be a separate cluster")
            secondary_name=os.getenv("MONGODB_SECOND_DB_NAME",name).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}",secondary_name):
                raise ValueError("Invalid secondary database name")
            # Same modest persistent-client pool as the existing Koyeb bot.
            self.secondary_client=MongoClient(uri2,tls=True,tlsAllowInvalidCertificates=False,
                tlsAllowInvalidHostnames=False,maxPoolSize=8,minPoolSize=0,
                serverSelectionTimeoutMS=5000,connectTimeoutMS=5000,
                socketTimeoutMS=15000,waitQueueTimeoutMS=5000)
            self.secondary_db=self.secondary_client[secondary_name]
            self.files=SplitCatalogue(self.files,self.secondary_db["files_"+token])
            # Execute before fresh_web.register_routes creates session indexes
            # and before Mongo bot startup can write settings/checkpoints.
            try:
                source_key=hashlib.sha256((str(urlsplit(original).hostname)+"/"+name).encode()).hexdigest()
                migrate_metadata(self.legacy_db,self.secondary_db,token,source_key)
            except Exception:
                raise RuntimeError("MongoDB metadata migration failed; old data unchanged. Check DB2 URI, quota and permissions.") from None
            self.db=self.secondary_db
        self.members=self.db["members_"+token]
        self.users=self.db["users_"+token]
        self.channels=self.db["channels_"+token]
        self.state=self.db["state_"+token]
        self.deletes=self.db["deletes_"+token]

    def setup(self):
        self.db.command("ping")
        if self.secondary_db is not None:
            self.legacy_db.command("ping")
        self.files.create_index("unique_file_id",unique=True)
        self.files.create_index("source_channel")
        self.files.create_index(RECENT_SORT)
        if isinstance(self.files,SplitCatalogue):
            self.files.create_index(NEW_INDEX_SORT)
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
            # New indexers may append the original channel message ID.
            if len(value) not in (len(FIELDS),len(FIELDS)+1):raise ValueError("Invalid catalogue metadata")
            row=dict(zip(FIELDS,value[:len(FIELDS)],strict=True))
            mid=value[-1] if len(value)>len(FIELDS) else None
            if channel is not None and isinstance(mid,int) and not isinstance(mid,bool) and mid>0:
                row["thumb_source_channel"]=int(channel)
                row["thumb_source_message_id"]=mid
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
            if unique not in docs:
                docs[unique]=row
            else:
                # Prefer a usable, newly observed thumbnail/reference.
                for key in ("thumbnail_file_id","thumb_source_channel","thumb_source_message_id"):
                    if row.get(key):docs[unique][key]=row[key]
        if not docs:return []
        # Reposts refresh recency on the same record, without duplicate files
        # or changing the existing source, access or file metadata.
        rows=list(docs.values())
        if isinstance(self.files,SplitCatalogue):
            rows=self.files.exclude_old(rows)
        if not rows:return []
        ops=[]
        for r in rows:
            # Only the active catalogue can be updated here. Keep a good ID
            # when a subsequent repost has no thumbnail; refresh known IDs
            # and source-message references without touching old DB1.
            thumb=r.get("thumbnail_file_id")
            fields={}
            if isinstance(thumb,str) and re.fullmatch(r"[A-Za-z0-9_-]{10,1024}",thumb) and thumb!=r["file_id"]:
                fields["thumbnail_file_id"]=r.pop("thumbnail_file_id")
            else:
                r["thumbnail_file_id"]=None
            for key in ("thumb_source_channel","thumb_source_message_id"):
                if key in r:fields[key]=r.pop(key)
            update={"$setOnInsert":r}
            if fields:update["$set"]=fields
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
        if isinstance(self.files,SplitCatalogue):
            # Both DBs remain searchable. New indexed matches appear before
            # legacy matches; paginate the combined result, retain filters.
            rows=list(self.files.find(match,{"name":1,"access":1,"file_size":1})
                .sort(RECENT_SORT).skip(max(0,int(offset))).limit(8).max_time_ms(5000))
            return rows,total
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

    def database_status(self):
        """Read-only owner snapshot. Report each cluster independently."""
        pairs = [("DB1",self.files.old),("DB2",self.files.new)] if isinstance(self.files,SplitCatalogue) else [("DB1",self.files)]
        reports=[]
        for label, collection in pairs:
            row={"label":label,"active":False,"files":None,"storage_bytes":None,
                 "mode":"New indexing" if label=="DB2" or len(pairs)==1 else "Read only"}
            try:
                collection.database.command("ping")
                row["active"]=True
            except Exception:
                reports.append(row)
                continue
            try:
                row["files"]=collection.estimated_document_count(maxTimeMS=5000)
            except Exception:
                pass
            try:
                stats=collection.database.command("dbStats")
                row["storage_bytes"]=int(stats["storageSize"])+int(stats["indexSize"])
            except Exception:
                pass
            reports.append(row)
        return reports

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
