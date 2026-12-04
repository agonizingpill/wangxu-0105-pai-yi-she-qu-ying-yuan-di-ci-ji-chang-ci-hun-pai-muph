"""Weight comparison trials, interrupted resumes and single-set activation."""
from concurrent.futures import ThreadPoolExecutor
import json

from domain import audience, curation, programming, weights
from domain.seed import AS_OF, AUDIENCE
from runtime.dispatch import invoke
from runtime.errors import BusinessError
from runtime.storage import connect

from tests.support import CinemaCase


class WeightTrialTest(CinemaCase):
    def widened_program(self):
        """Add gentle options so the top three can actually differ between weight sets."""
        self.add_showing("NAT-A","NAT","湿地晨光","nature","HALL-A",17600,18500,44,18)
        self.add_showing("LET-A","LET","纸页微光","letters","HALL-A",21600,22500,45,18)
        self.add_showing("DRA-A","DRA","檐下小憩","drama","HALL-B",23000,23900,45,20)

    def define(self,name,**changes):
        return weights.define(self.db,{"name":name,"as_of":AS_OF,**changes})

    def trial(self,name,candidate,audiences=None):
        return weights.create_trial(self.db,{"trial":name,"candidate":candidate,
                                             "audiences":audiences or [AUDIENCE],"as_of":AS_OF})

    def complete(self,name):
        return weights.run(self.db,{"trial":name,"as_of":AS_OF})

    def test_candidate_exposed_as_definition_while_only_one_stays_enabled(self):
        weights.define(self.db,{"name":"QUIET-V2","as_of":AS_OF})
        report=weights.status(self.db,{})
        self.assertEqual(report["active"]["code"],"quiet-program-v1")
        self.assertEqual([row["code"] for row in report["candidates"]],["QUIET-V2"])

    def test_favorite_theme_shortfall_rejects_the_candidate(self):
        self.widened_program()
        self.define("QUIET-V2",theme_novelty=0.6,venue_novelty=0.3)
        self.complete(self.trial("T-NOVEL","QUIET-V2")["trial"])
        report=weights.trial_report(self.db,"T-NOVEL")
        self.assertEqual(report["status"],"rejected")
        self.assertEqual(report["vetoed_audiences"],[AUDIENCE])
        row=report["results"][0]
        self.assertEqual(row["favorite"],"nature")
        self.assertEqual(row["baseline_favorite"],3)
        self.assertEqual(row["candidate_favorite"],1)
        with self.assertRaisesRegex(BusinessError,"favorite-theme"):
            weights.activate(self.db,{"candidate":"QUIET-V2","trial":"T-NOVEL","as_of":AS_OF})

    def test_equal_favorite_theme_counts_pass_and_enabling_switches_recommendations(self):
        self.define("QUIET-V2",declared=0.5,inferred=0.5)
        self.complete(self.trial("T-EQUAL","QUIET-V2")["trial"])
        outcome=weights.activate(self.db,{"candidate":"QUIET-V2","trial":"T-EQUAL","as_of":AS_OF})
        self.assertEqual(outcome["active"]["code"],"QUIET-V2")
        self.assertEqual(outcome["retired"],"quiet-program-v1")
        snapshot=curation.snapshot(self.db,AUDIENCE,AS_OF,3)
        self.assertEqual(snapshot["weights"],"QUIET-V2")
        self.assertEqual(snapshot["weights_version"],1)

    def test_resumed_trial_keeps_the_frozen_sample_through_later_changes(self):
        a=self.widened_program()
        self.define("QUIET-V2",declared=0.4,inferred=0.6)
        started=self.trial("T-RESUME","QUIET-V2",[AUDIENCE])
        digest=started["sample_digest"]
        self.assertEqual(weights.run(self.db,{"trial":"T-RESUME","batch":1,"as_of":AS_OF})["complete"],1)
        programming.retract_right(self.db,{"permit":"RIGHT-FOG-FILM","version":1,"reason":"中途撤权"})
        audience.update(self.db,{"audience":AUDIENCE,"version":1,"consent":True,"ceiling_db":30,
                        "aisle_minimum":12,"no_flash":True,"step_free":True,"captions":True,
                        "windows":[{"opens":16000,"closes":25000}],
                        "themes":[{"theme":"nature","preference":5},{"theme":"letters","preference":4}]})
        resumed=weights.run(self.db,{"trial":"T-RESUME","batch":2,"as_of":AS_OF})
        self.assertEqual(resumed["complete"],1)
        self.assertEqual(resumed["sample_digest"],digest)
        self.assertEqual(resumed["sample_as_of"],AS_OF)
        stored=json.loads(weights.trial_row(self.db,"T-RESUME")["sample"])
        self.assertTrue(any(row["showing"]=="FOG-18" for row in stored["listing"]))

    def test_completed_trial_is_stable_when_run_again(self):
        self.define("QUIET-V2")
        self.complete(self.trial("T-AGAIN","QUIET-V2")["trial"])
        first=weights.trial_report(self.db,"T-AGAIN")
        again=weights.run(self.db,{"trial":"T-AGAIN","as_of":AS_OF})
        self.assertEqual(first["results"],again["results"])
        self.assertEqual(again["status"],"passed")

    def test_concurrent_enables_leave_one_set_and_force_the_other_to_recompare(self):
        for name,trial in (("C-A","T-A"),("C-B","T-B")):
            invoke("define-weights",{"name":name,"declared":0.5,"inferred":0.5,"as_of":AS_OF},"operator",self.path)
            invoke("start-weight-trial",{"trial":trial,"candidate":name,"audiences":[AUDIENCE],"as_of":AS_OF},
                   "operator",self.path)
            invoke("run-weight-trial",{"trial":trial,"as_of":AS_OF},"operator",self.path)

        def release(argument):
            candidate,label=argument
            try:
                return invoke("enable-weights",{"candidate":candidate,"trial":label,"as_of":AS_OF},"admin",self.path)["active"]["code"]
            except BusinessError as error:
                return error

        with ThreadPoolExecutor(max_workers=2) as desk:
            outcomes=list(desk.map(release,[("C-A","T-A"),("C-B","T-B")]))
        enabled=[item for item in outcomes if isinstance(item,str)]
        refused=[item for item in outcomes if isinstance(item,BusinessError)]
        self.assertEqual(len(enabled),1)
        self.assertEqual(len(refused),1)
        self.assertRegex(str(refused[0]),"compare against the current weights")
        active=invoke("ranking-status",{},"viewer",self.path)["active"]
        self.assertEqual(active["code"],enabled[0])
        self.assertEqual(active["state"],"active")
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ranking_weights WHERE state='active'").fetchone()[0],1)

    def test_a_trial_passed_against_a_replaced_baseline_cannot_be_reused(self):
        self.define("C-A",declared=0.5,inferred=0.5)
        self.complete(self.trial("T-A","C-A")["trial"])
        weights.activate(self.db,{"candidate":"C-A","trial":"T-A","as_of":AS_OF})
        report=weights.trial_report(self.db,"T-A")
        self.assertRegex(report["stale"],"compare against the current weights")
        self.define("C-B",declared=0.5,inferred=0.5)
        self.complete(self.trial("T-B","C-B")["trial"])
        self.assertEqual(weights.activate(self.db,{"candidate":"C-B","trial":"T-B","as_of":AS_OF})["retired"],"C-A")

    def test_redefining_enabled_weights_is_refused_and_candidate_version_must_match(self):
        self.define("C-A",declared=0.5,inferred=0.5)
        self.complete(self.trial("T-A","C-A")["trial"])
        weights.activate(self.db,{"candidate":"C-A","trial":"T-A","as_of":AS_OF})
        with self.assertRaisesRegex(BusinessError,"cannot be redefined while enabled"):
            self.define("C-A",declared=0.6)
        self.define("C-B",declared=0.4,inferred=0.6)
        self.complete(self.trial("T-B","C-B")["trial"])
        self.define("C-B",declared=0.5,inferred=0.5)
        with self.assertRaisesRegex(BusinessError,"changed after the comparison"):
            weights.activate(self.db,{"candidate":"C-B","trial":"T-B","as_of":AS_OF})

    def test_only_enabled_weights_drive_the_recommendation_interface(self):
        self.define("C-B",declared=0.5,inferred=0.5)
        before=curation.snapshot(self.db,AUDIENCE,AS_OF,3)
        self.assertEqual(before["weights"],"quiet-program-v1")
        self.complete(self.trial("T-B","C-B")["trial"])
        weights.activate(self.db,{"candidate":"C-B","trial":"T-B","as_of":AS_OF})
        after=curation.snapshot(self.db,AUDIENCE,AS_OF,3)
        self.assertEqual(after["weights"],"C-B")
        self.assertNotEqual(after["fingerprint"],before["fingerprint"])

    def test_recommendation_interface_follows_the_current_calendar_not_an_old_trial(self):
        self.define("C-B",declared=0.5,inferred=0.5)
        self.complete(self.trial("T-B","C-B")["trial"])
        weights.activate(self.db,{"candidate":"C-B","trial":"T-B","as_of":AS_OF})
        programming.retract_right(self.db,{"permit":"RIGHT-FOG-FILM","version":1,"reason":"启用后撤权"})
        live=curation.snapshot(self.db,AUDIENCE,AS_OF,3)
        self.assertNotIn("FOG-18",{item["showing"] for item in live["options"]})
        calendar=programming.public_calendar(self.db,{"as_of":AS_OF})["published"]
        self.assertNotIn("FOG-18",{item["showing"] for item in calendar})

    def test_http_commands_require_the_appropriate_roles(self):
        invoke("define-weights",{"name":"C-B","as_of":AS_OF},"operator",self.path)
        with self.assertRaisesRegex(BusinessError,"Role"):
            invoke("start-weight-trial",{"trial":"T-B","candidate":"C-B","audiences":[AUDIENCE],"as_of":AS_OF},
                   "viewer",self.path)
        invoke("start-weight-trial",{"trial":"T-B","candidate":"C-B","audiences":[AUDIENCE],"as_of":AS_OF},
               "operator",self.path)
        invoke("run-weight-trial",{"trial":"T-B","as_of":AS_OF},"operator",self.path)
        with self.assertRaisesRegex(BusinessError,"Role"):
            invoke("enable-weights",{"candidate":"C-B","trial":"T-B","as_of":AS_OF},"operator",self.path)
        outcome=invoke("enable-weights",{"candidate":"C-B","trial":"T-B","as_of":AS_OF},"admin",self.path)
        self.assertEqual(outcome["active"]["code"],"C-B")
