ALTER TABLE events ADD COLUMN platform TEXT NOT NULL DEFAULT '';
ALTER TABLE events ADD COLUMN stack TEXT NOT NULL DEFAULT '';
ALTER TABLE events ADD COLUMN fingerprint TEXT NOT NULL DEFAULT '';
UPDATE events SET fingerprint=message WHERE kind='error';
CREATE INDEX visitor_time ON events(app,visitor,occurred);
CREATE TABLE recordings(event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, payload TEXT NOT NULL);
CREATE TABLE issues(app TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(app,fingerprint));
PRAGMA user_version=7;
