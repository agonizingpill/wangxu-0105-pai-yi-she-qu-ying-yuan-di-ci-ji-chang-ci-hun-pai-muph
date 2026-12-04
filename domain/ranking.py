"""Score frozen or live screenings against a versioned ranking weight set.

The arithmetic lives here so a comparison trial can replay the exact same
preferences, showings and rehearsals it froze when it started, independently
of any later change to the public calendar.
"""
from hashlib import sha256

from runtime.dispatch import canonical

from domain import audience, programming, sensory_review

DEFAULT_WEIGHTS={
    "code":"quiet-program-v1","version":1,
    "declared":0.65,"inferred":0.35,
    "beta_alpha":1.5,"beta_beta":1.5,
    "theme_novelty":0.075,"venue_novelty":0.045,
    "leeway_db":0.10,"leeway_lux":0.06,
}


def weight_parameters(record):
    """Pick the numeric weights out of a stored or default weight record."""
    return {
        "code":record["code"],"version":record["version"],
        "declared":record["declared"],"inferred":record["inferred"],
        "beta_alpha":record["beta_alpha"],"beta_beta":record["beta_beta"],
        "theme_novelty":record["theme_novelty"],"venue_novelty":record["venue_novelty"],
        "leeway_db":record["leeway_db"],"leeway_lux":record["leeway_lux"],
    }


def theme_score(profile,theme,observations,weights=DEFAULT_WEIGHTS):
    chosen,exposed=observations.get(theme,(0,0))[:2]
    inferred=(chosen+weights["beta_alpha"])/(exposed+weights["beta_alpha"]+weights["beta_beta"])
    declared=profile["themes"].get(theme,2)/5
    return weights["declared"]*declared+weights["inferred"]*inferred


def leeway(profile,proof,weights=DEFAULT_WEIGHTS):
    quieter=min(1,max(0,(profile["ceiling_db"]-proof["maximum_db"])/30))
    lit=min(1,max(0,(proof["aisle_lux"]-profile["aisle_minimum"])/25))
    return quieter*weights["leeway_db"]+lit*weights["leeway_lux"]


def public_world(conn,as_of):
    """Capture the published screenings and their rehearsals at one moment."""
    listing=[]
    for config in programming.public_calendar(conn,{"as_of":as_of})["published"]:
        proof=sensory_review.latest(conn,config,as_of)
        rights=programming.right(conn,config["permit"])
        listing.append({
            **dict(config),
            "permit_version":rights["version"],
            "proof":dict(proof) if proof else None,
        })
    return listing


def score_options(profile,listing,weights,as_of):
    """Score every feasible screening; reject those failing live constraints."""
    observations=profile.get("history") or {}
    selections=[]
    rejected={}
    for item in listing:
        proof=item.get("proof")
        problem=list(sensory_review.issues(item,proof,as_of))
        if item["arrangement"]!="gentle":
            problem.append("non_gentle_configuration")
        if not time_fit(profile,item):
            problem.append("outside_audience_availability")
        if not problem:
            problem.extend(sensory_review.eligible_for_audience(item,proof,profile))
        if problem:
            rejected[item["showing"]]=problem
            continue
        score=theme_score(profile,item["theme"],observations,weights)+leeway(profile,proof,weights)
        selections.append({
            "showing":item["showing"],"version":item["version"],"title":item["title"],
            "theme":item["theme"],"venue":item["venue"],"permit_version":item["permit_version"],
            "sensory_ref":proof["code"],"starts":item["starts"],"ends":item["ends"],
            "volume_db":proof["maximum_db"],"aisle_lux":proof["aisle_lux"],"score":round(score,8),
        })
    return selections,rejected


def evaluate(profile,listing,weights,as_of,limit):
    selections,rejected=score_options(profile,listing,weights,as_of)
    return diversify(selections,limit,weights),rejected


def time_fit(profile,session):
    return audience.time_fit(profile,session)


def diversify(pool,limit,weights=DEFAULT_WEIGHTS):
    remaining=sorted(pool,key=lambda item:(-item["score"],item["starts"],item["showing"]))
    selected=[]
    themes=set()
    venues=set()
    while remaining and len(selected)<limit:
        best=max(remaining,key=lambda item: (
            item["score"]+(weights["theme_novelty"] if item["theme"] not in themes else 0)
            +(weights["venue_novelty"] if item["venue"] not in venues else 0),
        ))
        remaining=[item for item in remaining if item["title"]!=best["title"]]
        themes.add(best["theme"])
        venues.add(best["venue"])
        selected.append({**best,"rank":len(selected)+1})
    return selected


def fingerprint(weights,profile_version,options,history):
    return sha256(canonical({
        "model":weights["code"],"model_version":weights["version"],
        "profile_version":profile_version,"chosen":options,"history":history,
    }).encode()).hexdigest()
