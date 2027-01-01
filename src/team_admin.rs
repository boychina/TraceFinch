use crate::*;
use axum::{Extension, http::StatusCode};
type Reply = Result<Json<Value>, StatusCode>;
pub const SCHEMA:&str="
CREATE TABLE IF NOT EXISTS suspended(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at INTEGER,actor TEXT,action TEXT,status INTEGER);
CREATE INDEX IF NOT EXISTS app_received ON events(app,received);
CREATE INDEX IF NOT EXISTS app_visitor ON events(app,visitor,occurred);";
#[derive(Clone)]
pub struct Directory(pub Vec<(String, String)>);
fn db(_: sqlx::Error) -> StatusCode {
    StatusCode::SERVICE_UNAVAILABLE
}
pub async fn list(State(pool): State<SqlitePool>, Extension(dir): Extension<Directory>) -> Reply {
    let suspended: Vec<String> = sqlx::query_scalar("SELECT name FROM suspended")
        .fetch_all(&pool)
        .await
        .map_err(db)?;
    let audit = sqlx::query_as::<_, (i64, String, String, i64)>(
        "SELECT at,actor,action,status FROM audit ORDER BY id DESC LIMIT 100",
    )
    .fetch_all(&pool)
    .await
    .map_err(db)?;
    Ok(Json(
        json!({"members":dir.0,"suspended":suspended,"audit":audit}),
    ))
}
#[derive(Deserialize)]
pub struct Change {
    name: String,
    suspend: bool,
}
pub async fn change(
    State(pool): State<SqlitePool>,
    Extension(dir): Extension<Directory>,
    Extension(actor): Extension<access::Member>,
    Json(c): Json<Change>,
) -> Reply {
    if !dir
        .0
        .iter()
        .any(|(name, role)| name == &c.name && role != "admin")
    {
        return Err(StatusCode::BAD_REQUEST);
    }
    let mut tx = pool.begin().await.map_err(db)?;
    sqlx::query(if c.suspend {
        "INSERT OR IGNORE INTO suspended VALUES(?)"
    } else {
        "DELETE FROM suspended WHERE name=?"
    })
    .bind(&c.name)
    .execute(&mut *tx)
    .await
    .map_err(db)?;
    let action = format!(
        "{} {}",
        if c.suspend { "suspend" } else { "restore" },
        c.name
    );
    sqlx::query("INSERT INTO audit(at,actor,action,status) VALUES(?,?,?,200)")
        .bind(millis())
        .bind(actor.name)
        .bind(action)
        .execute(&mut *tx)
        .await
        .map_err(db)?;
    tx.commit().await.map_err(db)?;
    Ok(Json(json!({"ok":true})))
}
