CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY,
 app TEXT NOT NULL, uid TEXT, kind TEXT NOT NULL, name TEXT NOT NULL,
 visitor TEXT, session TEXT, page TEXT NOT NULL, message TEXT NOT NULL,
 version TEXT NOT NULL, occurred INTEGER NOT NULL, received INTEGER NOT NULL,
 UNIQUE(app,uid)
);
CREATE INDEX IF NOT EXISTS app_time ON events(app,occurred);
CREATE INDEX IF NOT EXISTS session_time ON events(app,session,occurred);
