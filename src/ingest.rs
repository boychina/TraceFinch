use crate::*;
use axum::{body::Bytes, http::StatusCode};
use sha2::{Digest, Sha256};

type Failure = (StatusCode, &'static str);
#[derive(Deserialize)]
pub struct Image {
    v: String,
}
pub async fn image(
    state: State<SqlitePool>,
    Query(q): Query<Image>,
) -> Result<Json<Value>, Failure> {
    post(state, Bytes::from(q.v)).await
}

fn field<'a>(v: &'a Value, key: &str) -> Option<&'a str> {
    v[key].as_str().map(str::trim).filter(|s| !s.is_empty())
}
fn clip(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}
fn digest(app: &str, id: &str) -> String {
    format!("{:x}", Sha256::digest(format!("{app}\0{id}")))
}
fn db_err(e: sqlx::Error) -> Failure {
    eprintln!("storage: {e}");
    (StatusCode::SERVICE_UNAVAILABLE, "storage unavailable")
}
pub async fn post(State(pool): State<SqlitePool>, bytes: Bytes) -> Result<Json<Value>, Failure> {
    let bad = (
        StatusCode::BAD_REQUEST,
        "expected appCode and 1..500 events with eventType",
    );
    // SQLite has a single writer. Bound the waiting set, and keep read
    // connections available while bursts of SDK requests queue in FIFO order.
    static SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(64);
    static WRITER: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(1);
    let busy = (
        StatusCode::SERVICE_UNAVAILABLE,
        "collector busy; retry with the same eventUid",
    );
    let _slot = SLOTS.try_acquire().map_err(|_| busy)?;
    let _writer = tokio::time::timeout(Duration::from_secs(5), WRITER.acquire())
        .await
        .map_err(|_| busy)?
        .map_err(|_| busy)?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| bad)?;
    let base = &body["baseInfo"];
    let events = body["eventInfo"]
        .as_array()
        .filter(|a| (1..=500).contains(&a.len()))
        .ok_or(bad)?;
    let now = millis();
    let mut tx = pool.begin_with("BEGIN IMMEDIATE").await.map_err(db_err)?;
    let mut inserted = 0;
    let mut batch_app = None;
    for e in events {
        let get = |k: &str| field(e, k).or_else(|| field(base, k));
        let app = get("appCode").filter(|s| s.len() <= 128).ok_or(bad)?;
        if let Some(first) = batch_app {
            if first != app {
                return Err(bad);
            }
        } else {
            if field(base, "appCode").is_some_and(|v| v != app) {
                return Err(bad);
            }
            batch_app = Some(app);
            if env::var("FINCH_STRICT").as_deref() != Ok("1") {
                sqlx::query("INSERT INTO applications(app) VALUES(?) ON CONFLICT DO NOTHING")
                    .bind(app)
                    .execute(&mut *tx)
                    .await
                    .map_err(db_err)?;
            }
            let enabled: bool = sqlx::query_scalar("SELECT enabled FROM applications WHERE app=?")
                .bind(app)
                .fetch_optional(&mut *tx)
                .await
                .map_err(db_err)?
                .unwrap_or(false);
            if !enabled {
                return Err((StatusCode::FORBIDDEN, "ingestion paused"));
            }
        }
        let kind = field(e, "eventType")
            .filter(|s| s.len() <= 64)
            .ok_or(bad)?
            .to_ascii_lowercase();
        let ts = match e.get("triggerTime") {
            None => now,
            Some(t) => t
                .as_i64()
                .or_else(|| t.as_str()?.parse().ok())
                .filter(|t| *t > 0 && *t <= now + 300_000)
                .ok_or((
                    StatusCode::BAD_REQUEST,
                    "invalid triggerTime in milliseconds",
                ))?,
        };
        let visitor = get("userUuid")
            .or_else(|| get("sdkUserUuid"))
            .map(|v| digest(app, v));
        let session = get("sessionId").map(|s| digest(app, s));
        let page = get("triggerPageUrl")
            .or_else(|| get("pageUrl"))
            .or_else(|| get("requestUri"))
            .unwrap_or("")
            .split(['?', '#'])
            .next()
            .unwrap_or("");
        let name = field(e, "eventName")
            .or_else(|| field(e, "eventId"))
            .unwrap_or("");
        let msg = if kind == "error" {
            field(e, "errMessage")
                .or_else(|| field(e, "message"))
                .unwrap_or(name)
        } else {
            ""
        };
        let stack = clip(field(e, "errStack").unwrap_or(""), 8192);
        let fingerprint = if kind == "error" {
            let first = stack
                .lines()
                .find(|l| l.trim_start().starts_with("at ") || l.contains('@'))
                .unwrap_or("");
            let normalized = clip(msg, 512)
                .split_ascii_whitespace()
                .map(|t| if t.parse::<u64>().is_ok() { "#" } else { t })
                .collect::<Vec<_>>()
                .join(" ");
            if first.is_empty() {
                normalized
            } else {
                format!("{normalized} | {}", clip(first.trim(), 200))
            }
        } else {
            String::new()
        };
        let result=sqlx::query("INSERT INTO events(app,uid,kind,name,visitor,session,page,message,version,occurred,received,platform,stack,fingerprint)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(app,uid) DO NOTHING")
            .bind(app).bind(field(e,"eventUid").map(|s|digest(app,s))).bind(&kind)
            .bind(clip(name,128)).bind(visitor).bind(session).bind(clip(page,512))
            .bind(clip(msg,512)).bind(clip(get("appVersion").or_else(||get("version")).or_else(||field(&base["ext"],"appVersion")).unwrap_or(""),80))
            .bind(ts).bind(now).bind(clip(get("platform").unwrap_or(""),80)).bind(stack).bind(fingerprint)
            .execute(&mut *tx).await.map_err(db_err)?;
        inserted += result.rows_affected();
        if result.rows_affected() == 1 && kind == "custom" {
            workspace::validate(
                &mut tx,
                app,
                &clip(name, 128),
                e,
                result.last_insert_rowid(),
            )
            .await
            .map_err(db_err)?;
        }
        if result.rows_affected() == 1 && kind == "performance" {
            for (metric, value) in releases::samples(e) {
                sqlx::query("INSERT INTO timings(event_id,metric,value) VALUES(?,?,?)")
                    .bind(result.last_insert_rowid())
                    .bind(metric)
                    .bind(value)
                    .execute(&mut *tx)
                    .await
                    .map_err(db_err)?;
            }
        }
        if result.rows_affected() == 1
            && env::var("FINCH_REPLAY").as_deref() == Ok("1")
            && (e["recordscreen"].is_array() || e["recordscreen"].is_string())
        {
            sqlx::query("INSERT INTO recordings VALUES(?,?)")
                .bind(result.last_insert_rowid())
                .bind(e["recordscreen"].to_string())
                .execute(&mut *tx)
                .await
                .map_err(db_err)?;
        }
    }
    tx.commit().await.map_err(db_err)?;
    Ok(Json(
        json!({"code":200,"inserted":inserted,"duplicates":events.len() as u64-inserted}),
    ))
}
