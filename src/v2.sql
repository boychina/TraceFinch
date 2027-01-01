CREATE TABLE applications (
 app TEXT PRIMARY KEY NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1))
);
INSERT INTO applications(app) SELECT DISTINCT app FROM events;
PRAGMA user_version=2;
