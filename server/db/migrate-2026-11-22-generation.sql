-- 消除阶段按需生成：三张表（纯加法，可先于代码上线）。
--
-- 旧代码不认识这三张表，加完照常工作；新代码缺表会在第一次触发时报错，而不是静默降级。
-- 生产库当前这三张表都是空的，无需任何回填。
--
--   mysql -uroot quiz < server/db/migrate-2026-11-22-generation.sql
--
-- 与 schema.sql 末尾的三段完全一致；改一处必须同步另一处，否则 schema parity 会红。

CREATE TABLE IF NOT EXISTS generation_task (
  task_id            VARCHAR(64)       NOT NULL,
  student_id         CHAR(26)          NOT NULL,
  diagnostic_node_id VARCHAR(24)       NOT NULL,
  weakness_id        CHAR(26)          NOT NULL,
  primary_causes     JSON              NOT NULL,
  need_count         INT               NOT NULL,
  need_medium        INT               NOT NULL,
  need_hard          INT               NOT NULL,
  exclude_question_ids JSON            NOT NULL,
  status             VARCHAR(16)       NOT NULL DEFAULT 'pending',
  attempt            INT               NOT NULL DEFAULT 0,
  reclaims           INT               NOT NULL DEFAULT 0,
  active_key         VARCHAR(100)      NULL,
  fallback_questions JSON              NULL,
  error              TEXT              NULL,
  created_at         DATETIME          NOT NULL,
  started_at         DATETIME          NULL,
  finished_at        DATETIME          NULL,
  PRIMARY KEY (task_id),
  UNIQUE KEY uk_generation_active (active_key),
  KEY idx_generation_status (status, created_at),
  KEY idx_generation_student_week (student_id, created_at),
  KEY idx_generation_node (diagnostic_node_id, student_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS generated_question (
  question_id        VARCHAR(64)       NOT NULL,
  task_id            VARCHAR(64)       NOT NULL,
  diagnostic_node_id VARCHAR(24)       NOT NULL,
  ability_tag        VARCHAR(32)       NOT NULL,
  difficulty         TINYINT UNSIGNED  NOT NULL,
  question_type      VARCHAR(16)       NOT NULL,
  stem               TEXT              NOT NULL,
  options            JSON              NULL,
  correct_answer     TEXT              NOT NULL,
  explanation        TEXT              NULL,
  source             VARCHAR(16)       NOT NULL DEFAULT 'generated',
  status             VARCHAR(16)       NOT NULL DEFAULT 'active',
  verify_flags       JSON              NULL,
  usage_count        INT               NOT NULL DEFAULT 0,
  correct_count      INT               NOT NULL DEFAULT 0,
  correct_rate       DECIMAL(5,4)      NULL,
  created_at         DATETIME          NOT NULL,
  suspended_at       DATETIME          NULL,
  reviewed_at        DATETIME          NULL,
  review_result      VARCHAR(16)       NULL,
  PRIMARY KEY (question_id),
  CONSTRAINT ck_generated_source CHECK (source = 'generated'),
  KEY idx_generated_node_status (diagnostic_node_id, status),
  KEY idx_generated_cell (diagnostic_node_id, ability_tag, difficulty, status),
  KEY idx_generated_task (task_id),
  KEY idx_generated_monitor (status, usage_count, correct_rate)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS generation_attempt (
  id          CHAR(26)      NOT NULL,
  question_id VARCHAR(64)   NOT NULL,
  device_id   CHAR(26)      NOT NULL,
  chosen      VARCHAR(64)   NULL,
  is_correct  TINYINT(1)    NOT NULL DEFAULT 0,
  answered_at DATETIME      NOT NULL,
  PRIMARY KEY (id),
  KEY idx_generation_attempt_question (question_id, answered_at),
  KEY idx_generation_attempt_device (device_id, answered_at),
  CONSTRAINT fk_gattempt_question FOREIGN KEY (question_id)
    REFERENCES generated_question (question_id) ON DELETE CASCADE
) ENGINE=InnoDB;
