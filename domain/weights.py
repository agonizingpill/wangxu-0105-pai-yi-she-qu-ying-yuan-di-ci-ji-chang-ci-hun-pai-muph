"""Version ranking weights, compare candidates on a frozen audience sample, and enable one set.

A comparison trial freezes the sampled audiences' preferences, the public
screenings and their rehearsals at the moment it starts. When a run is
interrupted, resuming it replays exactly that frozen world instead of reading
the current calendar. A candidate is released only when no sampled audience
keeps fewer favorite-theme showings among its first three recommendations than
the in-use weights kept. Enabling happens under one write transaction, so of two
weight sets seeking release, whichever still matches the enabled baseline wins
and the other must be compared against the newly enabled set.
"""
from hashlib import sha256
import json

from runtime.dispatch import canonical
from runtime.errors import BusinessError

from domain import audience, ranking
from domain.input import code, integer, number, require_row, transition, value

TOP=3
ORDER=("declared","inferred","beta_alpha","beta_beta","theme_novelty","venue_novelty","leeway_db","leeway_lux")


def pick(data,name,aliases=()):
    seen=[key for key in (name,*aliases,"code") if key in data]
    if len(seen)>1:
        raise BusinessError(f"Use one of {', '.join((name,*aliases,'code'))} to identify the record",400)
    if not seen:
        raise BusinessError(f"{name} is required",400)
    return code(data,seen[0])


def record(conn,key):
    return require_row(conn.execute("SELECT * FROM ranking_weights WHERE code=?",(key,)).fetchone(),
                       "Ranking weight set not found")


def current(conn):
    row=conn.execute("SELECT * FROM ranking_weights WHERE state='active'").fetchone()
    return dict(row) if row else dict(ranking.DEFAULT_WEIGHTS)


def describe_record(row):
    return {"code":row["code"],"label":row["label"],"version":row["version"],"state":row["state"],
            **{name:row[name] for name in ORDER}}


def status(conn,data):
    active=conn.execute("SELECT * FROM ranking_weights WHERE state='active'").fetchone()
    candidates=conn.execute("SELECT * FROM ranking_weights WHERE state='candidate' ORDER BY code").fetchall()
    retired=conn.execute("SELECT * FROM ranking_weights WHERE state='retired' ORDER BY code").fetchall()
    trials=conn.execute("SELECT * FROM weight_trials ORDER BY updated_at DESC,code LIMIT 20").fetchall()
    return {"active":describe_record(active) if active else None,
            "candidates":[describe_record(row) for row in candidates],
            "retired":[describe_record(row) for row in retired],
            "trials":[trial_summary(row) for row in trials]}


def define(conn,data):
    key=pick(data,"name",("weights",))
    previous=conn.execute("SELECT * FROM ranking_weights WHERE code=?",(key,)).fetchone()
    if previous and previous["state"]=="active":
        raise BusinessError("The in-use weight set cannot be redefined while enabled")
    fallback=previous if previous else current(conn)
    settings={}
    for name,low,high in (("declared",0.0,2.0),("inferred",0.0,2.0),("beta_alpha",0.1,20.0),
                          ("beta_beta",0.1,20.0),("theme_novelty",0.0,2.0),("venue_novelty",0.0,2.0),
                          ("leeway_db",0.0,1.0),("leeway_lux",0.0,1.0)):
        settings[name]=number(data,name,low,high) if name in data else float(
            fallback[name] if name in fallback.keys() else ranking.DEFAULT_WEIGHTS[name]
        )
    if settings["declared"]+settings["inferred"]<=0:
        raise BusinessError("Declared and inferred theme weights cannot both be zero")
    label=value(data,"label",minimum=2,maximum=80) if "label" in data else f"candidate {key}"
    version=(previous["version"]+1) if previous else 1
    if previous:
        conn.execute(
            """
            UPDATE ranking_weights SET label=?,declared=?,inferred=?,beta_alpha=?,beta_beta=?,
              theme_novelty=?,venue_novelty=?,leeway_db=?,leeway_lux=?,state='candidate',version=?
            WHERE code=?
            """,(label,*(settings[name] for name in ORDER),version,key))
    else:
        conn.execute(
            """
            INSERT INTO ranking_weights(code,label,declared,inferred,beta_alpha,beta_beta,
              theme_novelty,venue_novelty,leeway_db,leeway_lux,state,version,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,'candidate',?,?)
            """,(key,label,*(settings[name] for name in ORDER),version,integer(data,"as_of")))
    transition(conn,key,"ranking-weights-defined",str(version))
    return describe_record(record(conn,key))


def audience_codes(body,bound=24):
    for name in ("audiences","sample","audience"):
        items=body.get(name)
        if items is None:
            continue
        if isinstance(items,str):
            items=[items]
        if not isinstance(items,list) or not 1<=len(items)<=bound:
            raise BusinessError(f"{name} must list one to {bound} audiences",400)
        result=[]
        for item in items:
            if not isinstance(item,str) or not item.strip():
                raise BusinessError(f"{name} entries must be audience codes",400)
            if item not in result:
                result.append(item)
        return result
    raise BusinessError("audiences must list one to %d audiences"%bound,400)


def freeze_audience(conn,key):
    profile=audience.active(conn,key)
    history={theme:[chosen,exposed] for theme,(chosen,exposed) in audience.watch_history(conn,key).items()}
    return {"code":key,"profile":profile,"history":history}


def create_trial(conn,data):
    trial_key=pick(data,"trial",("comparison",))
    candidate_key=pick(data,"candidate",("weights","name"))
    candidate=record(conn,candidate_key)
    if candidate["state"]=="active":
        raise BusinessError("The in-use weight set does not need a comparison trial")
    baseline=current(conn)
    moment=integer(data,"as_of")
    sample_audiences=audience_codes(data)
    frozen=[freeze_audience(conn,item) for item in sample_audiences]
    sample={"audiences":frozen,"listing":ranking.public_world(conn,moment),"as_of":moment,
            "limit":TOP,"weights":{"candidate":ranking.weight_parameters(candidate),
                                   "baseline":ranking.weight_parameters(baseline)}}
    digest=sha256(canonical(sample).encode()).hexdigest()
    conn.execute(
        """
        INSERT INTO weight_trials(code,candidate,baseline,candidate_version,baseline_version,as_of,
          top_count,sample,digest,status,results,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,'running','[]',?)
        """,(trial_key,candidate_key,baseline["code"],candidate["version"],baseline["version"],
             moment,TOP,canonical(sample),digest,moment))
    transition(conn,trial_key,"weight-trial-started",digest)
    return trial_report(conn,trial_key)


def trial_row(conn,key):
    require_row(conn.execute("SELECT code FROM weight_trials WHERE code=?",(key,)).fetchone(),
                "Ranking weight trial not found")
    return conn.execute("SELECT * FROM weight_trials WHERE code=?",(key,)).fetchone()


def verdict(results):
    vetoed=[item["audience"] for item in results if not item["kept_favorite"]]
    return {"passed":not vetoed,"vetoed_audiences":vetoed}


def trial_summary(row):
    sample=json.loads(row["sample"])
    results=json.loads(row["results"])
    return {"trial":row["code"],"candidate":row["candidate"],"baseline":row["baseline"],
            "status":row["status"],"as_of":row["as_of"],"complete":len(results),
            "sampled":len(sample["audiences"]),"sample_as_of":sample["as_of"],
            "sample_digest":row["digest"],
            "passed":row["status"]=="passed",
            "vetoed_audiences":[item["audience"] for item in results if not item["kept_favorite"]]}


def stale_reason(conn,row):
    if row["status"]=="running":
        return "Trial is still running"
    candidate=record(conn,row["candidate"])
    if candidate["version"]!=row["candidate_version"]:
        return "Candidate weights changed after the trial started"
    active=conn.execute("SELECT * FROM ranking_weights WHERE state='active'").fetchone()
    if not active or active["code"]!=row["baseline"] or active["version"]!=row["baseline_version"]:
        return "Enabled weights changed since the trial started; compare against the current weights"
    return None


def report(conn,data):
    """Command entry point for reading one comparison trial."""
    return trial_report(conn,pick(data,"trial",("comparison",)))


def trial_report(conn,key):
    row=trial_row(conn,key)
    sample=json.loads(row["sample"])
    summary=trial_summary(row)
    summary["sample"]={"audiences":[item["code"] for item in sample["audiences"]],
                       "listing":len(sample["listing"])}
    summary["results"]=json.loads(row["results"])
    summary["stale"]=stale_reason(conn,row) if row["status"]!="rejected" else None
    return summary


def favorite_for(profile,history):
    declared=profile.get("themes") or {}
    if declared:
        return sorted(declared.items(),key=lambda item:(-item[1],-history.get(item[0],[0,0])[0],item[0]))[0][0]
    if history:
        return sorted(history.items(),key=lambda item:(-item[1][0],item[0]))[0][0]
    return None


def compare_audience(candidate_weights,baseline_weights,sample,frozen):
    profile={**frozen["profile"],"history":frozen["history"]}
    moment,limit=sample["as_of"],sample["limit"]
    candidate_top=ranking.evaluate(profile,sample["listing"],candidate_weights,moment,limit)[0]
    baseline_top=ranking.evaluate(profile,sample["listing"],baseline_weights,moment,limit)[0]
    favorite=favorite_for(frozen["profile"],frozen["history"])
    candidate_count=sum(1 for item in candidate_top if favorite and item["theme"]==favorite)
    baseline_count=sum(1 for item in baseline_top if favorite and item["theme"]==favorite)
    return {"audience":frozen["code"],"favorite":favorite,
            "candidate_favorite":candidate_count,"baseline_favorite":baseline_count,
            "kept_favorite":favorite is None or candidate_count>=baseline_count,
            "candidate_top":[item["showing"] for item in candidate_top],
            "baseline_top":[item["showing"] for item in baseline_top]}


def run(conn,data):
    key=pick(data,"trial",("comparison",))
    row=trial_row(conn,key)
    if row["status"]!="running":
        return trial_report(conn,key)
    sample=json.loads(row["sample"])
    results=json.loads(row["results"])
    remaining=len(sample["audiences"])-len(results)
    batch=integer(data,"batch",minimum=1,maximum=remaining) if "batch" in data else remaining
    for frozen in sample["audiences"][len(results):len(results)+batch]:
        results.append(compare_audience(sample["weights"]["candidate"],sample["weights"]["baseline"],sample,frozen))
    finished=len(results)>=len(sample["audiences"])
    outcome=verdict(results)
    state="passed" if finished and outcome["passed"] else ("rejected" if finished else "running")
    conn.execute("UPDATE weight_trials SET results=?,status=?,updated_at=? WHERE code=?",
                 (canonical(results),state,integer(data,"as_of"),key))
    transition(conn,key,"weight-trial-"+state,json.dumps(outcome,sort_keys=True))
    return trial_report(conn,key)


def activate(conn,data):
    key=pick(data,"candidate",("weights","name"))
    trial_key=pick(data,"trial",("comparison",))
    candidate=record(conn,key)
    row=trial_row(conn,trial_key)
    if candidate["state"]=="active":
        raise BusinessError("This weight set is already enabled")
    if row["candidate"]!=key:
        raise BusinessError("Trial does not compare this weight set")
    if row["status"]=="running":
        raise BusinessError("Comparison trial is not complete")
    if row["status"]!="passed":
        raise BusinessError("New weights drop favorite-theme showings for: "+
                            ", ".join(item["audience"] for item in json.loads(row["results"])
                                      if not item["kept_favorite"]))
    if row["candidate_version"]!=candidate["version"]:
        raise BusinessError("Candidate weights changed after the comparison; run a new trial")
    enabled=current(conn)
    if row["baseline"]!=enabled["code"] or row["baseline_version"]!=enabled["version"]:
        raise BusinessError("Enabled weights changed since this trial; compare against the current weights")
    conn.execute("UPDATE ranking_weights SET state='retired' WHERE state='active'")
    conn.execute("UPDATE ranking_weights SET state='active' WHERE code=?",(key,))
    conn.execute("INSERT INTO weight_activations(code,candidate,trial,baseline,activated_at) VALUES(?,?,?,?,?)",
                 (trial_key,key,trial_key,row["baseline"],integer(data,"as_of")))
    transition(conn,key,"ranking-weights-enabled",trial_key)
    return {"active":describe_record(record(conn,key)),"retired":row["baseline"],"trial":trial_key}
