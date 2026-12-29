-- Response of readers in public channels. One row is one post, measured about two days after it appeared.
CREATE TABLE IF NOT EXISTS channel_posts (
    source TEXT NOT NULL, post TEXT NOT NULL, published_at TEXT NOT NULL, seen_at TEXT NOT NULL,
    views INTEGER NOT NULL, reactions INTEGER NOT NULL, topic TEXT, form TEXT,
    PRIMARY KEY (source,post)
);
CREATE INDEX IF NOT EXISTS posts_by_date ON channel_posts(published_at);
