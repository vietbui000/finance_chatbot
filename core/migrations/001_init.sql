-- Bảng ứng dụng ban đầu (ARCHITECTURE §4.3). Thời gian lưu dạng ISO-8601 kèm múi giờ.

CREATE TABLE users (
    telegram_id INTEGER PRIMARY KEY,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    tier        TEXT NOT NULL DEFAULT 'public' CHECK (tier IN ('public', 'premium', 'admin')),
    settings    TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE watchlist (
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    ticker      TEXT NOT NULL,
    rules       TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (telegram_id, ticker)
);

CREATE TABLE portfolio (
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    ticker      TEXT NOT NULL,
    quantity    REAL NOT NULL CHECK (quantity >= 0),
    avg_price   REAL,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (telegram_id, ticker)
);

CREATE TABLE alerts_sent (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    ticker      TEXT NOT NULL,
    alert_type  TEXT NOT NULL,
    dedup_key   TEXT NOT NULL,
    sent_at     TEXT NOT NULL,
    payload     TEXT,
    UNIQUE (telegram_id, dedup_key)
);
CREATE INDEX idx_alerts_sent_lookup ON alerts_sent (telegram_id, ticker, alert_type, sent_at);

CREATE TABLE news_inbox (
    news_id     TEXT PRIMARY KEY,
    ticker      TEXT,
    source      TEXT NOT NULL,
    received_at TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'processing', 'done', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    payload     TEXT,
    error       TEXT
);
CREATE INDEX idx_news_inbox_status ON news_inbox (status, received_at);

CREATE TABLE bars_1m (
    ticker TEXT NOT NULL,
    ts     TEXT NOT NULL,
    open   REAL, high REAL, low REAL, close REAL,
    volume REAL, value REAL,
    PRIMARY KEY (ticker, ts)
) WITHOUT ROWID;

CREATE TABLE job_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task        TEXT NOT NULL,
    run_date    TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    error       TEXT
);
CREATE INDEX idx_job_runs_task_date ON job_runs (task, run_date)
