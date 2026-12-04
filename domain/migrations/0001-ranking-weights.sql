-- Ranking weight revisions, frozen comparison trials and the single enabled set.
CREATE TABLE ranking_weights(
  code TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  declared REAL NOT NULL CHECK(declared BETWEEN 0 AND 2),
  inferred REAL NOT NULL CHECK(inferred BETWEEN 0 AND 2),
  beta_alpha REAL NOT NULL CHECK(beta_alpha BETWEEN 0.1 AND 20),
  beta_beta REAL NOT NULL CHECK(beta_beta BETWEEN 0.1 AND 20),
  theme_novelty REAL NOT NULL CHECK(theme_novelty BETWEEN 0 AND 2),
  venue_novelty REAL NOT NULL CHECK(venue_novelty BETWEEN 0 AND 2),
  leeway_db REAL NOT NULL CHECK(leeway_db BETWEEN 0 AND 1),
  leeway_lux REAL NOT NULL CHECK(leeway_lux BETWEEN 0 AND 1),
  state TEXT NOT NULL CHECK(state IN ('active','candidate','retired')),
  version INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL
);
-- At most one weight set is in use at a time.
CREATE UNIQUE INDEX single_enabled_ranking_weight ON ranking_weights(state) WHERE state='active';

CREATE TABLE weight_trials(
  code TEXT PRIMARY KEY,
  candidate TEXT NOT NULL REFERENCES ranking_weights(code),
  baseline TEXT NOT NULL REFERENCES ranking_weights(code),
  candidate_version INTEGER NOT NULL,
  baseline_version INTEGER NOT NULL,
  as_of INTEGER NOT NULL,
  top_count INTEGER NOT NULL CHECK(top_count>0),
  sample TEXT NOT NULL,
  digest TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('running','passed','rejected')),
  results TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX weight_trials_by_candidate ON weight_trials(candidate,updated_at);

CREATE TABLE weight_activations(
  code TEXT PRIMARY KEY,
  candidate TEXT NOT NULL REFERENCES ranking_weights(code),
  trial TEXT NOT NULL REFERENCES weight_trials(code),
  baseline TEXT NOT NULL,
  activated_at INTEGER NOT NULL
);

INSERT INTO ranking_weights(
  code,label,declared,inferred,beta_alpha,beta_beta,theme_novelty,venue_novelty,leeway_db,leeway_lux,state,version,created_at
) VALUES(
  'quiet-program-v1','在用低刺激混排',0.65,0.35,1.5,1.5,0.075,0.045,0.10,0.06,'active',1,0
);
