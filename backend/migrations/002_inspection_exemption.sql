-- 闭馆低风险物件免检归位、按柜区抽检与补查派位工作流
CREATE TABLE exemption_programs (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL UNIQUE REFERENCES runs(id),
    created_by uuid NOT NULL REFERENCES users(id),
    duty_threshold numeric(6,4) NOT NULL CHECK (duty_threshold > 0 AND duty_threshold < 1),
    confidence numeric(5,4) NOT NULL CHECK (confidence > 0 AND confidence < 1),
    zone_sample_size integer NOT NULL CHECK (zone_sample_size BETWEEN 1 AND 5000),
    sampling_seed bigint NOT NULL,
    recheck_capacity integer NOT NULL CHECK (recheck_capacity BETWEEN 0 AND 100000),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE exemption_items (
    program_id uuid NOT NULL REFERENCES exemption_programs(id) ON DELETE CASCADE,
    item_id text NOT NULL,
    zone text NOT NULL,
    risk_class text NOT NULL CHECK (risk_class IN ('low-risk','physical-conflict')),
    item_state text NOT NULL CHECK (item_state IN ('waiting-reshelve','exempt-reshelved','sampled-pending-receipt',
                                                   'checked-ok','checked-miss','corrected','recheck-queued',
                                                   'recheck-assigned','recheck-done')),
    sampled boolean NOT NULL DEFAULT false,
    sample_seq integer,
    ledger_seq bigint NOT NULL DEFAULT 0,
    reshelved_at timestamptz,
    reshelve_bound numeric(7,6),
    receipt_missing boolean NOT NULL DEFAULT false,
    reshelve_event_id bigint,
    PRIMARY KEY (program_id, item_id)
);
CREATE INDEX exemption_items_state ON exemption_items (program_id, item_state, item_id);
CREATE TABLE exemption_zone_rollups (
    program_id uuid NOT NULL REFERENCES exemption_programs(id) ON DELETE CASCADE,
    zone text NOT NULL,
    issue_state text NOT NULL CHECK (issue_state IN ('issuing','stopped')),
    sampled_count integer NOT NULL DEFAULT 0,
    checked_count integer NOT NULL DEFAULT 0,
    miss_count integer NOT NULL DEFAULT 0,
    corrected_count integer NOT NULL DEFAULT 0,
    bound numeric(7,6),
    stopped_at timestamptz,
    stop_seq bigint,
    updated_seq bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (program_id, zone)
);
CREATE TABLE exemption_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    program_id uuid NOT NULL REFERENCES exemption_programs(id) ON DELETE CASCADE,
    seq bigint NOT NULL,
    event_type text NOT NULL CHECK (event_type IN ('program-created','reshelve','receipt','correction',
                                                   'recheck-request','recheck-allocate','recheck-complete')),
    item_id text,
    request_key text,
    payload jsonb NOT NULL,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (program_id, seq)
);
CREATE UNIQUE INDEX exemption_events_request_key ON exemption_events (program_id, actor_id, request_key)
    WHERE request_key IS NOT NULL;
CREATE INDEX exemption_events_order ON exemption_events (program_id, seq);
CREATE TABLE recheck_tasks (
    id uuid PRIMARY KEY,
    program_id uuid NOT NULL REFERENCES exemption_programs(id) ON DELETE CASCADE,
    item_id text NOT NULL,
    priority text NOT NULL CHECK (priority IN ('physical-conflict','stopped-zone-exempt','manual')),
    task_state text NOT NULL CHECK (task_state IN ('waiting','assigned','done','cancelled')),
    origin_seq bigint NOT NULL,
    assigned_at timestamptz,
    completed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (program_id, item_id)
);
CREATE INDEX recheck_tasks_queue ON recheck_tasks (program_id, task_state, priority, origin_seq, id)
    WHERE task_state IN ('waiting','assigned');
