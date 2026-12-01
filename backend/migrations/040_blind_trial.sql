-- 主题模型盲测：先冻结稿件、模型与训练样本，再双盲标注、收答卷、统一公布。
CREATE TABLE blind_trials (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    status text NOT NULL DEFAULT 'setup'
        CHECK (status IN ('setup', 'sealed', 'published')),
    sealed_at timestamptz,
    published_at timestamptz,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE blind_trial_manuscripts (
    trial bigint NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    final_topic text CHECK (final_topic IN ('history', 'craft', 'education')),
    PRIMARY KEY (trial, manuscript)
);

CREATE TABLE blind_trial_models (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trial bigint NOT NULL REFERENCES blind_trials(id),
    model_key text NOT NULL,
    algorithm text NOT NULL CHECK (algorithm IN ('char_nb', 'word_nb')),
    description text NOT NULL,
    corpus_sha256 char(64) NOT NULL,
    sample_count integer NOT NULL DEFAULT 0 CHECK (sample_count >= 0),
    UNIQUE (trial, model_key)
);

-- 封板时锁定的训练样本快照；测试稿及其同摘要参考稿一律不得入表。
CREATE TABLE blind_trial_training (
    trial bigint NOT NULL REFERENCES blind_trials(id),
    model bigint NOT NULL REFERENCES blind_trial_models(id),
    reference text NOT NULL REFERENCES topic_references(code),
    topic text NOT NULL,
    synopsis text NOT NULL,
    PRIMARY KEY (model, reference)
);

-- 两位编辑各自的标签只追加、可按版本留痕；定标前互不可见。
CREATE TABLE blind_editor_labels (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trial bigint NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    editor text NOT NULL,
    topic text NOT NULL CHECK (topic IN ('history', 'craft', 'education')),
    submitted_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (trial, manuscript, editor)
);

-- 分歧由第三人定夺，定夺人不得是两位标注编辑之一。
CREATE TABLE blind_adjudications (
    trial bigint NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    topic text NOT NULL CHECK (topic IN ('history', 'craft', 'education')),
    adjudicator text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (trial, manuscript)
);

-- 每稿每模型只保留一份有效答卷；判不出（abstain）也算一次有效作答。
CREATE TABLE blind_answer_attempts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model bigint NOT NULL REFERENCES blind_trial_models(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    status text NOT NULL CHECK (status IN ('queued', 'answered', 'abstained', 'failed')),
    predicted_topic text CHECK (predicted_topic IN ('history', 'craft', 'education')),
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (model, manuscript)
);
CREATE INDEX blind_attempts_open ON blind_answer_attempts(model) WHERE status IN ('queued', 'failed');
