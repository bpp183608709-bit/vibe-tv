-- SQLite mirror of schema.sql, for local acceptance runs only. Production is MySQL 8.
--
-- Why a second file at all: the TV-side acceptance suite has to run on the developer machine, and this
-- machine has no MySQL. Keeping the port to one file beats inventing an ORM.
--
-- RULES
--   * Table and column names must match schema.sql exactly. `python3 -m server.tools.check_schema_parity`
--     compares the two files and fails on any drift, so a column added on one side cannot silently rot.
--   * Types are the closest SQLite equivalent: ENUM -> TEXT + CHECK, UNSIGNED -> INTEGER, JSON -> TEXT,
--     DATE/DATETIME -> TEXT (ISO-8601). The application never relies on a type that only MySQL has.
--   * ON UPDATE CURRENT_TIMESTAMP does not exist here; the application writes updated_at itself, which
--     it has to do anyway to stay portable.
--   * Foreign keys are declared but only enforced when `PRAGMA foreign_keys = ON` (server/app/db.py does).

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- content

CREATE TABLE subject (
  id          INTEGER NOT NULL,
  code        TEXT    NOT NULL,
  name_zh     TEXT    NOT NULL,
  sort_order  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE (code)
);

CREATE TABLE textbook (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  subject_id  INTEGER NOT NULL,
  publisher   TEXT    NOT NULL,
  grade       INTEGER NOT NULL,
  term        TEXT    NOT NULL CHECK (term IN ('up','down')),
  title_zh    TEXT    NOT NULL,
  is_active   INTEGER NOT NULL DEFAULT 1,
  UNIQUE (subject_id, publisher, grade, term),
  FOREIGN KEY (subject_id) REFERENCES subject (id)
);

CREATE TABLE unit (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  textbook_id  INTEGER NOT NULL,
  ordinal      INTEGER NOT NULL,
  code         TEXT    NULL,                     -- aggregate node id, 'math-6up-u01' / 'math-6up-u-review'
  name_zh      TEXT    NOT NULL,
  week_start   INTEGER NULL,
  UNIQUE (textbook_id, ordinal),
  UNIQUE (code),
  FOREIGN KEY (textbook_id) REFERENCES textbook (id)
);

CREATE TABLE topic (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  unit_id      INTEGER NOT NULL,
  ordinal      INTEGER NOT NULL,
  chapter_order INTEGER NOT NULL DEFAULT 0,      -- copied from unit.ordinal; the picker reads this
  code         TEXT    NULL,                     -- stable business key, 'math-6up-d01'
  name_zh      TEXT    NOT NULL,
  summary_zh   TEXT    NULL,
  -- JSON array of {source_id, name, evidence, assessment_prompt}: the textbook's own sub-points this
  -- node covers. TEXT because SQLite has no JSON type (the MySQL side is JSON).
  micro_nodes_json TEXT NULL,
  source_ids_json TEXT NULL,                     -- taxonomy ids behind micro_nodes, same order
  prereq_json  TEXT    NULL,                     -- taxonomy ids that should be solid first; advisory
  knowledge_type TEXT  NULL,                     -- procedural/conceptual/grammar/阅读理解/... see RULES
  UNIQUE (unit_id, ordinal),
  UNIQUE (code),
  FOREIGN KEY (unit_id) REFERENCES unit (id)
);

CREATE TABLE question (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  textbook_id      INTEGER NOT NULL,
  unit_id          INTEGER NULL,                 -- empty by design: a question hangs from a node, not a chapter
  topic_id         INTEGER NOT NULL,
  code             TEXT    NULL,                 -- stable business key from the question file
  subject_id       INTEGER NULL,                 -- denormalised from the textbook
  angle            TEXT    NOT NULL CHECK (angle IN ('recall','understand','apply')),
  ability_tag      TEXT    NULL,                  -- subject-specific ability; see docs/RULES.md §2.3a
  difficulty       INTEGER NOT NULL,
  qtype            TEXT    NOT NULL CHECK (qtype IN ('choice','fill')),
  stem             TEXT    NOT NULL,
  stem_len         INTEGER NOT NULL,
  answer_norm      TEXT    NULL,
  explanation_zh   TEXT    NULL,
  verify_status    TEXT    NOT NULL DEFAULT 'draft'
                     CHECK (verify_status IN ('draft','sympy_ok','manual_ok','rejected')),
  verify_note      TEXT    NULL,
  distractor_score INTEGER NULL,
  source           TEXT    NOT NULL DEFAULT 'ai' CHECK (source IN ('ai','manual')),
  template_key     TEXT    NOT NULL DEFAULT 'manual',
  param_hash       TEXT    NOT NULL DEFAULT '',
  created_at       TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  retired_at       TEXT    NULL,
  origin           TEXT    NOT NULL DEFAULT 'seed'
                     CHECK (origin IN ('seed','template','ai_similar')),
  source_wrong_item TEXT   NULL,                  -- which mistake caused it; NULL for seeds
  owner_device     TEXT    NULL,                  -- set = one TV's own question, NULL = public bank
  UNIQUE (topic_id, template_key, param_hash),
  FOREIGN KEY (textbook_id) REFERENCES textbook (id),
  FOREIGN KEY (topic_id) REFERENCES topic (id)
);
CREATE INDEX idx_question_pick  ON question (unit_id, difficulty, angle, id);
CREATE INDEX idx_question_topic ON question (topic_id, difficulty);

CREATE TABLE question_option (
  question_id  INTEGER NOT NULL,
  label        TEXT    NOT NULL,
  text         TEXT    NOT NULL,
  is_correct   INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (question_id, label),
  FOREIGN KEY (question_id) REFERENCES question (id) ON DELETE CASCADE
);

CREATE TABLE question_answer (
  question_id  INTEGER NOT NULL,
  ordinal      INTEGER NOT NULL,
  text_raw     TEXT    NOT NULL,
  cmp_kind     TEXT    NOT NULL DEFAULT 'exact' CHECK (cmp_kind IN ('exact','numeric','text')),
  PRIMARY KEY (question_id, ordinal),
  FOREIGN KEY (question_id) REFERENCES question (id) ON DELETE CASCADE
);

CREATE TABLE question_topic (
  question_id  INTEGER NOT NULL,
  topic_id     INTEGER NOT NULL,
  is_primary   INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (question_id, topic_id),
  FOREIGN KEY (question_id) REFERENCES question (id) ON DELETE CASCADE,
  FOREIGN KEY (topic_id) REFERENCES topic (id)
);
CREATE INDEX idx_qt_topic ON question_topic (topic_id);

-- ---------------------------------------------------------------- runtime

CREATE TABLE device (
  id              TEXT NOT NULL,
  name            TEXT NULL,
  pair_code_hash  TEXT NULL,
  pair_expires_at TEXT NULL,
  bound_at        TEXT NULL,
  token_hash      TEXT NULL,
  secret_hash     TEXT NULL,                    -- sha256 of the TV's bearer secret; NULL = pre-auth row
  app_version     TEXT NULL,
  last_seen_at    TEXT NULL,
  revoked_at      TEXT NULL,
  created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE (pair_code_hash)
);
CREATE INDEX idx_device_token ON device (token_hash);

CREATE TABLE device_config (
  device_id   TEXT    NOT NULL,
  config_json TEXT    NOT NULL,
  version     INTEGER NOT NULL DEFAULT 1,
  updated_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id),
  FOREIGN KEY (device_id) REFERENCES device (id)
);

CREATE TABLE daily_state (
  device_id      TEXT    NOT NULL,
  day_key        TEXT    NOT NULL,
  success_count  INTEGER NOT NULL DEFAULT 0,
  awarded_ms     INTEGER NOT NULL DEFAULT 0,
  attempt_count  INTEGER NOT NULL DEFAULT 0,
  fail_count     INTEGER NOT NULL DEFAULT 0,
  cooldown_until TEXT    NULL,
  used_ms        INTEGER NOT NULL DEFAULT 0,    -- what the TV says it watched today (heartbeat)
  used_at        TEXT    NULL,                  -- when it last said so; NULL means never, not zero
  -- Today's mix snapshot (docs/WRONGBOOK.md §6.6). NULL on rows written before this feature, which the
  -- picker reads as "no snapshot yet, take one now".
  mix_state      TEXT    NULL CHECK (mix_state IN ('S0','S1','S2','S3')),
  mix_c          INTEGER NULL,
  mix_r          INTEGER NULL,
  mix_n          INTEGER NULL,
  mix_deepest    INTEGER NULL,                  -- deepest weak level at snapshot time (frozen)
  mix_note       TEXT    NULL,
  updated_at     TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id, day_key),
  FOREIGN KEY (device_id) REFERENCES device (id)
);

CREATE TABLE quiz_session (
  id                TEXT    NOT NULL,
  device_id         TEXT    NOT NULL,
  day_key           TEXT    NOT NULL,
  issued_at         TEXT    NOT NULL,
  expires_at        TEXT    NOT NULL,
  status            TEXT    NOT NULL DEFAULT 'issued'
                      CHECK (status IN ('issued','submitted','expired','void')),
  target_difficulty INTEGER NOT NULL DEFAULT 2,
  question_ids      TEXT    NOT NULL,
  score             INTEGER NULL,
  passed            INTEGER NULL,
  award_ms          INTEGER NULL,
  ticket_jti        TEXT    NULL,
  review_question_ids TEXT  NULL,               -- JSON array: which of the served ones were review slots
  created_at        TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  FOREIGN KEY (device_id) REFERENCES device (id)
);
CREATE INDEX idx_session_device_day ON quiz_session (device_id, day_key);

CREATE TABLE quiz_answer (
  session_id      TEXT    NOT NULL,
  question_id     INTEGER NOT NULL,
  device_id       TEXT    NOT NULL,
  answered_day    TEXT    NULL,
  chosen          TEXT    NULL,
  is_correct      INTEGER NOT NULL DEFAULT 0,
  diagnostic_node_id TEXT NULL,                  -- topic.code, so the row is readable without a join
  ability_tag     TEXT    NULL,
  flagged_unknown INTEGER NOT NULL DEFAULT 0,
  answered_at     TEXT    NULL,
  PRIMARY KEY (session_id, question_id),
  FOREIGN KEY (session_id) REFERENCES quiz_session (id) ON DELETE CASCADE,
  FOREIGN KEY (question_id) REFERENCES question (id)
);
CREATE INDEX idx_answer_recent   ON quiz_answer (device_id, answered_day, question_id);
CREATE INDEX idx_answer_question ON quiz_answer (question_id, session_id);

CREATE TABLE ticket (
  jti         TEXT    NOT NULL,
  device_id   TEXT    NOT NULL,
  session_id  TEXT    NOT NULL,
  day_key     TEXT    NOT NULL,
  award_ms    INTEGER NOT NULL,
  issued_at   TEXT    NOT NULL,
  expires_at  TEXT    NOT NULL,
  redeemed_at TEXT    NULL,
  PRIMARY KEY (jti),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (session_id) REFERENCES quiz_session (id)
);
CREATE INDEX idx_ticket_device_day ON ticket (device_id, day_key);

CREATE TABLE curriculum_progress (
  device_id            TEXT    NOT NULL,
  textbook_id          INTEGER NOT NULL,
  current_unit_ordinal INTEGER NOT NULL DEFAULT 1,
  updated_by           TEXT    NOT NULL DEFAULT 'calendar'
                         CHECK (updated_by IN ('calendar','parent','child')),
  updated_at           TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id, textbook_id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (textbook_id) REFERENCES textbook (id)
);

CREATE TABLE term_anchor (
  device_id   TEXT NOT NULL,
  start_date  TEXT NOT NULL,
  updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id),
  FOREIGN KEY (device_id) REFERENCES device (id)
);

CREATE TABLE topic_signal (
  device_id      TEXT    NOT NULL,
  topic_id       INTEGER NOT NULL,
  right_count    INTEGER NOT NULL DEFAULT 0,
  wrong_count    INTEGER NOT NULL DEFAULT 0,
  unknown_count  INTEGER NOT NULL DEFAULT 0,
  unknown_streak INTEGER NOT NULL DEFAULT 0,
  last_seen_at   TEXT    NULL,
  PRIMARY KEY (device_id, topic_id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id) REFERENCES topic (id)
);
CREATE INDEX idx_signal_wrong ON topic_signal (device_id, wrong_count);

-- Every write a parent makes through the H5, and every settings change the TV pushes back. The spec
-- asks for it (docs/PARENTAL.md, 家长 H5: 所有改动写操作留痕) and it is also the only way to answer
-- "who set 30 minutes?" when the two ends disagree. `fields` is a JSON array of the keys that changed,
-- so a reader does not have to diff two blobs to see what moved.
CREATE TABLE config_audit (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id  TEXT    NOT NULL,
  source     TEXT    NOT NULL CHECK (source IN ('h5','tv','migrate')),
  -- Which account did it, once there are accounts. Null means "the TV itself" or a write from
  -- before this column existed; `source` says which side, this says who.
  account_id TEXT    NULL,
  fields     TEXT    NOT NULL,
  old_json   TEXT    NULL,
  new_json   TEXT    NOT NULL,
  created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (device_id) REFERENCES device (id)
);
CREATE INDEX idx_audit_device ON config_audit (device_id, created_at);

-- ---------------------------------------------------------------- accounts (docs/ACCOUNT.md)
-- The phone's credential is an account now, not a device token. Email is a login name and nothing
-- more: there is no mail gateway, so nothing proves the address belongs to whoever typed it. What it
-- does buy is an identity the audit table and the bindings can point at.
CREATE TABLE account (
  id            TEXT NOT NULL,                 -- ULID, like every other id here
  email         TEXT NOT NULL,                 -- as typed, for display
  email_key     TEXT NOT NULL,                 -- lower(trim(email)); the unique one
  password_hash TEXT NOT NULL,                 -- scrypt$N$r$p$<salt>$<hash>, self-describing
  fail_count    INTEGER NOT NULL DEFAULT 0,    -- consecutive wrong passwords, persisted so a
  locked_until  TEXT    NULL,                  -- restart does not hand out a fresh budget
  recovery_question    TEXT NULL,              -- asked back on the phone when the password is lost;
  recovery_answer_hash TEXT NULL,              -- hashed with the same scrypt, never kept in clear
  recover_fail_count   INTEGER NOT NULL DEFAULT 0,  -- wrong answers, a separate budget from the
  recover_locked_until TEXT    NULL,                -- password, so one does not spend the other
  created_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_login_at TEXT    NULL,
  disabled_at   TEXT    NULL,
  PRIMARY KEY (id)
);
CREATE UNIQUE INDEX uk_account_email ON account (email_key);

-- One row per signed-in browser. Only the hash of the cookie value is kept, the same rule the device
-- token followed. Expiry is sliding: used within 30 days and it is pushed out again, up to 90.
CREATE TABLE account_session (
  token_hash   TEXT NOT NULL,
  account_id   TEXT NOT NULL,
  created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen_at TEXT NULL,
  expires_at   TEXT NOT NULL,
  PRIMARY KEY (token_hash),
  FOREIGN KEY (account_id) REFERENCES account (id)
);
CREATE INDEX idx_session_account ON account_session (account_id, expires_at);

-- Who may look at which television. Many-to-many on purpose (A2): two parents, one TV; one parent,
-- two TVs. `device.bound_at` is the derived "at least one account still holds this TV".
CREATE TABLE account_device (
  account_id TEXT NOT NULL,
  device_id  TEXT NOT NULL,
  bound_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (account_id, device_id),
  FOREIGN KEY (account_id) REFERENCES account (id),
  FOREIGN KEY (device_id) REFERENCES device (id)
);
CREATE INDEX idx_device_accounts ON account_device (device_id);

-- ---------------------------------------------------------------- wrong book (docs/WRONGBOOK.md)
-- Nothing here is ever shown to the child. No topic name, no counter, no "review this" wording reaches
-- the TV (docs/WRONGBOOK.md §10): these tables feed the picker and the parent H5, and only those two.
-- Kept at the end of the file on purpose: paper.account_id points at account, and MySQL refuses a
-- foreign key whose target table has not been created yet. Moving this block up breaks the import.

CREATE TABLE paper (
  id             TEXT    NOT NULL,
  device_id      TEXT    NOT NULL,
  account_id     TEXT    NOT NULL,
  subject_id     INTEGER NULL,
  shot_count     INTEGER NOT NULL DEFAULT 0,
  ocr_status     TEXT    NOT NULL DEFAULT 'none'
                   CHECK (ocr_status IN ('none','queued','done','failed')),
  item_total     INTEGER NOT NULL DEFAULT 0,
  item_confirmed INTEGER NOT NULL DEFAULT 0,
  captured_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  confirmed_at   TEXT    NULL,
  purge_at       TEXT    NOT NULL,
  purged_at      TEXT    NULL,
  PRIMARY KEY (id),
  FOREIGN KEY (device_id)  REFERENCES device (id),
  FOREIGN KEY (account_id) REFERENCES account (id),
  FOREIGN KEY (subject_id) REFERENCES subject (id)
);
CREATE INDEX idx_paper_device ON paper (device_id, captured_at);
CREATE INDEX idx_paper_purge  ON paper (purge_at);

CREATE TABLE wrong_item (
  id          TEXT    NOT NULL,
  device_id   TEXT    NOT NULL,
  source      TEXT    NOT NULL CHECK (source IN ('tv','paper')),
  question_id INTEGER NULL,
  paper_id    TEXT    NULL,
  topic_id    INTEGER NOT NULL,
  stem_text   TEXT    NULL,
  occurred_on TEXT    NOT NULL,
  status      TEXT    NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('pending','confirmed','rejected','purged')),
  confidence  TEXT    NULL CHECK (confidence IN ('high','low')),
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  FOREIGN KEY (device_id)   REFERENCES device (id),
  FOREIGN KEY (topic_id)    REFERENCES topic (id),
  FOREIGN KEY (question_id) REFERENCES question (id),
  FOREIGN KEY (paper_id)    REFERENCES paper (id)
);
CREATE INDEX idx_wrong_item_topic    ON wrong_item (device_id, topic_id, occurred_on);
CREATE INDEX idx_wrong_item_paper    ON wrong_item (paper_id);
CREATE INDEX idx_wrong_item_question ON wrong_item (question_id);

CREATE TABLE topic_mastery (
  device_id     TEXT    NOT NULL,
  topic_id      INTEGER NOT NULL,
  score         INTEGER NOT NULL DEFAULT 0,       -- 0..100 mastery; higher is better
  level         INTEGER NOT NULL DEFAULT 0,       -- 0 not mastered .. 3 extended
  weight_x10    INTEGER NOT NULL DEFAULT 10,
  target_qty    INTEGER NOT NULL DEFAULT 0,
  ready_qty     INTEGER NOT NULL DEFAULT 0,
  -- The rolling window over the last 10 answers, weighted easy 10 / medium 15 / hard 20 (x10).
  sample_count       INTEGER NOT NULL DEFAULT 0,
  weight_sum_x10     INTEGER NOT NULL DEFAULT 0,
  correct_weight_x10 INTEGER NOT NULL DEFAULT 0,
  acc_x1000          INTEGER NOT NULL DEFAULT 0,
  hard_right         INTEGER NOT NULL DEFAULT 0,
  seq           INTEGER NOT NULL DEFAULT 0,       -- per-topic sequence; the window's sort key
  bias          INTEGER NOT NULL DEFAULT 0,       -- parent's correction, clamped to ±30
  right_streak  INTEGER NOT NULL DEFAULT 0,       -- unused since the weighted model; kept for rows
  wrong_streak  INTEGER NOT NULL DEFAULT 0,       -- five in a row pauses the topic for three days
  paused_until  TEXT    NULL,
  total_wrong   INTEGER NOT NULL DEFAULT 0,
  total_right   INTEGER NOT NULL DEFAULT 0,
  weak_since    TEXT    NULL,                     -- when it became weak; NULL while it is not
  ability_breakdown_json TEXT NULL,               -- [{tag, acc, sample}] over the same window
  last_event_at TEXT    NULL,
  updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id, topic_id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id)  REFERENCES topic (id)
);
CREATE INDEX idx_mastery_weak ON topic_mastery (device_id, level);

-- Mastery per (device, topic, ability line). A separate table, not a second key on topic_mastery: the
-- node row answers "how is this node" (weak list, mix quota, review segment), this one answers "how is
-- this line of it" (drill-down, targeted re-ask). The window is per cell — four lines sharing one
-- ten-row window could never each hold MIN_SAMPLE (3) rows.
CREATE TABLE ability_mastery (
  device_id     TEXT    NOT NULL,
  topic_id      INTEGER NOT NULL,
  ability_tag   TEXT    NOT NULL,
  score         INTEGER NOT NULL DEFAULT 0,
  level         INTEGER NOT NULL DEFAULT 0,
  sample_count       INTEGER NOT NULL DEFAULT 0,
  weight_sum_x10     INTEGER NOT NULL DEFAULT 0,
  correct_weight_x10 INTEGER NOT NULL DEFAULT 0,
  acc_x1000          INTEGER NOT NULL DEFAULT 0,
  hard_right         INTEGER NOT NULL DEFAULT 0,
  seq           INTEGER NOT NULL DEFAULT 0,
  weak_since    TEXT    NULL,
  updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id, topic_id, ability_tag),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id)  REFERENCES topic (id)
);
CREATE INDEX idx_ability_weak ON ability_mastery (device_id, level);

-- The weak list, materialised: one row per (device, topic), written in the same transaction as the
-- mastery update that caused it. `resolved` is a flag, not a delete, so "was he weak last month" stays
-- answerable; a relapse clears it on the same row.
CREATE TABLE weakness (
  weakness_id    TEXT    NOT NULL,
  device_id      TEXT    NOT NULL,
  topic_id       INTEGER NOT NULL,
  diagnostic_node_id TEXT NOT NULL,               -- topic.code
  mastery_level  INTEGER NOT NULL,                -- 0 or 1
  weighted_accuracy INTEGER NOT NULL,             -- x1000, same scale as topic_mastery.acc_x1000
  sample_count   INTEGER NOT NULL,
  evidence_question_ids TEXT NULL,                -- JSON array of question codes
  parent_aggregate_node_id TEXT NOT NULL,         -- unit.code
  parent_aggregate_name    TEXT NOT NULL,
  resolved       INTEGER NOT NULL DEFAULT 0,      -- 0 = active, 1 = resolved
  opened_at      TEXT    NOT NULL,
  initial_level  INTEGER NULL,
  detection_snapshot TEXT NULL,
  detection_history  TEXT NULL,
  current_window_snapshot TEXT NULL,
  closing_snapshot   TEXT NULL,
  cause_tags     TEXT NULL,
  cause_status   TEXT NULL,
  resolved_at    TEXT NULL,
  reopen_count   INTEGER NOT NULL DEFAULT 0,
  reopened_at    TEXT NULL,
  last_practiced_at TEXT NULL,
  updated_at     TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (weakness_id),
  UNIQUE (device_id, topic_id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id)  REFERENCES topic (id)
);

CREATE TABLE mastery_event (
  id          TEXT    NOT NULL,
  device_id   TEXT    NOT NULL,
  topic_id    INTEGER NOT NULL,
  question_id INTEGER NULL,                       -- the question this row is evidence for
  ability_tag TEXT    NULL,                       -- copied from the question; NULL for a paper mistake
  -- One line on purpose: migrate.py reads one column declaration per line.
  kind        TEXT    NOT NULL CHECK (kind IN ('tv_wrong','tv_right','paper_wrong','streak_bonus','parent_adjust','bad_question_void')),
  delta       INTEGER NOT NULL,                   -- score_after - score_before
  score_after INTEGER NOT NULL,
  is_correct  INTEGER NULL,                       -- evidence, on counted rows only
  difficulty  INTEGER NULL,                       -- 1/2/3; NULL for a paper mistake
  weight_x10  INTEGER NULL,
  counted     INTEGER NOT NULL DEFAULT 0,         -- 1 = inside the rolling window
  acc_after   INTEGER NULL,
  sample_after INTEGER NULL,
  seq         INTEGER NOT NULL DEFAULT 0,
  ref_id      TEXT    NULL,
  note        TEXT    NULL,
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id)  REFERENCES topic (id)
);
CREATE INDEX idx_event_window ON mastery_event (device_id, topic_id, seq);
CREATE INDEX idx_event_ability ON mastery_event (device_id, topic_id, ability_tag, seq);
CREATE INDEX idx_mastery_event_topic ON mastery_event (device_id, topic_id, created_at);

CREATE TABLE gen_task (
  id          TEXT    NOT NULL,
  device_id   TEXT    NOT NULL,
  topic_id    INTEGER NOT NULL,
  level       INTEGER NOT NULL,
  need_count  INTEGER NOT NULL,
  done_count  INTEGER NOT NULL DEFAULT 0,
  route       TEXT    NOT NULL DEFAULT 'template' CHECK (route IN ('template')),
  status      TEXT    NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','done','failed','skipped')),
  attempts    INTEGER NOT NULL DEFAULT 0,
  last_error  TEXT    NULL,
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  FOREIGN KEY (device_id) REFERENCES device (id),
  FOREIGN KEY (topic_id)  REFERENCES topic (id)
);
CREATE INDEX idx_gen_queued ON gen_task (status, created_at);
CREATE INDEX idx_gen_topic  ON gen_task (device_id, topic_id, status);

-- ---------------------------------------------------------------------------
-- 消除阶段的按需生成（MySQL 侧见 schema.sql 同名三表；类型按 SQLite 取最近等价物）
-- ---------------------------------------------------------------------------
CREATE TABLE generation_task (
  task_id            TEXT    NOT NULL,
  student_id         TEXT    NOT NULL,
  diagnostic_node_id TEXT    NOT NULL,
  weakness_id        TEXT    NOT NULL,
  primary_causes     TEXT    NOT NULL,               -- JSON array
  need_count         INTEGER NOT NULL,
  need_medium        INTEGER NOT NULL,
  need_hard          INTEGER NOT NULL,
  exclude_question_ids TEXT  NOT NULL,               -- JSON array
  status             TEXT    NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending','running','validating','done','failed')),
  attempt            INTEGER NOT NULL DEFAULT 0,
  reclaims           INTEGER NOT NULL DEFAULT 0,
  active_key         TEXT    NULL,
  fallback_questions TEXT    NULL,                   -- JSON array, 仅当前学生可见
  error              TEXT    NULL,
  created_at         TEXT    NOT NULL,
  started_at         TEXT    NULL,
  finished_at        TEXT    NULL,
  PRIMARY KEY (task_id),
  UNIQUE (active_key)
);
CREATE INDEX idx_generation_status ON generation_task (status, created_at);
CREATE INDEX idx_generation_student_week ON generation_task (student_id, created_at);
CREATE INDEX idx_generation_node ON generation_task (diagnostic_node_id, student_id);

CREATE TABLE generated_question (
  question_id        TEXT    NOT NULL,
  task_id            TEXT    NOT NULL,
  diagnostic_node_id TEXT    NOT NULL,
  ability_tag        TEXT    NOT NULL,
  difficulty         INTEGER NOT NULL,
  question_type      TEXT    NOT NULL,
  stem               TEXT    NOT NULL,
  options            TEXT    NULL,                   -- JSON array
  correct_answer     TEXT    NOT NULL,
  explanation        TEXT    NULL,
  source             TEXT    NOT NULL DEFAULT 'generated'
                       CHECK (source = 'generated'),   -- review 题只进会话，不进本表
  status             TEXT    NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active','suspended','rejected')),
  verify_flags       TEXT    NULL,                   -- JSON object
  usage_count        INTEGER NOT NULL DEFAULT 0,
  correct_count      INTEGER NOT NULL DEFAULT 0,
  correct_rate       REAL    NULL,
  created_at         TEXT    NOT NULL,
  suspended_at       TEXT    NULL,
  reviewed_at        TEXT    NULL,
  review_result      TEXT    NULL,
  PRIMARY KEY (question_id)
);
CREATE INDEX idx_generated_node_status ON generated_question (diagnostic_node_id, status);
CREATE INDEX idx_generated_cell ON generated_question (diagnostic_node_id, ability_tag, difficulty, status);
CREATE INDEX idx_generated_task ON generated_question (task_id);
CREATE INDEX idx_generated_monitor ON generated_question (status, usage_count, correct_rate);

CREATE TABLE generation_attempt (
  id          TEXT NOT NULL,
  question_id TEXT NOT NULL,
  device_id   TEXT NOT NULL,
  chosen      TEXT NULL,
  is_correct  INTEGER NOT NULL DEFAULT 0,
  answered_at TEXT NOT NULL,
  PRIMARY KEY (id),
  FOREIGN KEY (question_id) REFERENCES generated_question (question_id) ON DELETE CASCADE
);
CREATE INDEX idx_generation_attempt_question ON generation_attempt (question_id, answered_at);
CREATE INDEX idx_generation_attempt_device ON generation_attempt (device_id, answered_at);
