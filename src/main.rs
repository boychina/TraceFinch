mod access;
mod analytics;
mod digest;
mod ingest;
mod mcp;
mod ops;
mod otlp;
mod pulse;
mod releases;
mod report;
mod team_admin;
mod teams;
mod warehouse;
mod workspace;
use axum::{
    Json, Router,
    extract::{Query, State},
    response::Html,
    routing::get,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{
    SqlitePool,
    sqlite::{SqliteConnectOptions, SqliteJournalMode},
};
use std::{
    env,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tower_http::cors::CorsLayer;
fn millis() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    if env::args().nth(1).as_deref() == Some("mcp") {
        return mcp::serve().await;
    }
    if env::args().nth(1).as_deref() == Some("--version") {
        println!("TraceFinch {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    if let Ok(file) = env::var("FINCH_TEAMS") {
        return teams::run(&file).await;
    }
    let access = access::Access::from_env();
    let policy = ops::Policy::read()?;
    let host = if env::var("FINCH_CONTAINER").as_deref() == Ok("1") {
        if env::var_os("FINCH_ADMIN_TOKEN").is_none()
            || env::var("FINCH_STRICT").as_deref() != Ok("1")
        {
            return Err("Container requires admin token and strict mode".into());
        }
        "0.0.0.0"
    } else {
        "127.0.0.1"
    };
    let port = env::var("FINCH_PORT")
        .unwrap_or("17001".into())
        .parse::<u16>()?;
    let path = env::var("FINCH_DB").unwrap_or("tracefinch.db".into());
    let pool = SqlitePool::connect_with(
        SqliteConnectOptions::new()
            .filename(&path)
            .create_if_missing(true)
            .journal_mode(SqliteJournalMode::Wal)
            .busy_timeout(Duration::from_secs(5)),
    )
    .await?;
    let mut tx = pool.begin_with("BEGIN IMMEDIATE").await?;
    let version: i64 = sqlx::query_scalar("PRAGMA user_version")
        .fetch_one(&mut *tx)
        .await?;
    if !matches!(version, 0..=2 | 7) {
        return Err("Database requires newer TraceFinch".into());
    }
    if version == 0 {
        sqlx::raw_sql(include_str!("schema.sql"))
            .execute(&mut *tx)
            .await?;
    }
    if version < 2 {
        sqlx::raw_sql(include_str!("v2.sql"))
            .execute(&mut *tx)
            .await?;
    }
    if version < 7 {
        sqlx::raw_sql(include_str!("v7.sql"))
            .execute(&mut *tx)
            .await?;
    }
    sqlx::query("CREATE INDEX IF NOT EXISTS received_idx ON events(received)")
        .execute(&mut *tx)
        .await?;
    sqlx::raw_sql("CREATE TABLE IF NOT EXISTS timings(event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,metric TEXT NOT NULL,value REAL NOT NULL,PRIMARY KEY(event_id,metric));
    CREATE INDEX IF NOT EXISTS error_version ON events(app,version,fingerprint,occurred) WHERE kind='error';").execute(&mut *tx).await?;
    sqlx::raw_sql(include_str!("v20.sql"))
        .execute(&mut *tx)
        .await?;
    sqlx::raw_sql(team_admin::SCHEMA).execute(&mut *tx).await?;
    tx.commit().await?;
    let warehouse = warehouse::Warehouse::open(&pool)
        .await
        .map_err(|e| std::io::Error::other(e.to_string()))?;
    let console = Router::new()
        .route("/api/team",get(team_admin::list).post(team_admin::change))
        .layer(axum::Extension(access.directory()))
        .route("/api/cohorts",get(pulse::cohorts))
        .route("/api/pulse",get(pulse::live).post(pulse::explain))
        .route("/api/warehouse",get(warehouse::totals))
        .route("/api/daily",get(digest::daily))
        .layer(axum::Extension(warehouse.clone()))
        .route("/api/catalog",get(workspace::catalog).post(workspace::define))
        .route("/api/panels",get(workspace::panels).post(workspace::save_panel))
        .route("/api/notes",get(workspace::notes).post(workspace::note))
        .route("/api/deployments",get(workspace::builds).post(workspace::deploy).layer(axum::extract::DefaultBodyLimit::max(16*1024*1024)))
        .route("/api/apps", get(report::apps).post(access::change))
        .route("/api/releases", get(releases::compare))
        .route("/api/report", get(report::report))
        .route("/api/events", get(report::events))
        .route(
            "/api/me",
            get(|axum::Extension(admin): axum::Extension<bool>,axum::Extension(m):axum::Extension<access::Member>| async move {
                Json(json!({"admin":admin,"name":m.name,"role":m.role,"team":env::var("FINCH_TEAM").ok(),"dsn":env::var("FINCH_WRITE_KEY").map(|k|format!("/collect/{k}")).unwrap_or("/trackweb".into())}))
            }),
        )
        .route("/api/insights", get(analytics::insights))
        .route("/api/recording", get(analytics::recording))
        .route("/api/issues", axum::routing::post(analytics::status))
        .route(
            "/api/investigate",
            get(analytics::local).post(analytics::investigate),
        )
        .route("/api/health", get(ops::health))
        .layer(axum::Extension(policy.clone()))
        .route_layer(axum::middleware::from_fn_with_state(
            (access,pool.clone()),
            access::authorize,
        ));
    let collect = get(ingest::image).post(ingest::post);
    // rrweb needs access to its own nested document. Isolate it on another origin.
    let replay_port = env::var("FINCH_REPLAY_PORT")
        .unwrap_or("0".into())
        .parse::<u16>()?;
    let replay_listener = tokio::net::TcpListener::bind((host, replay_port)).await?;
    let replay_origin = format!("http://127.0.0.1:{}", replay_listener.local_addr()?.port());
    let player = Router::new()
        .route("/favicon.svg", get(icon))
        .route("/player", get(|| async {
            ([
                ("content-type","text/html; charset=utf-8"),
                ("content-security-policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; frame-src 'self' about: blob:")
            ],concat!("<link rel=icon href=/favicon.svg><title>TraceFinch · 回放</title><style>",include_str!("../ui/vendor/player.css"),"</style><script>",include_str!("../ui/vendor/player.js"),"\n</script>",include_str!("../ui/player.html")))
        }));
    tokio::spawn(async move {
        if let Err(e) = axum::serve(replay_listener, player).await {
            eprintln!("replay: {e}")
        }
    });
    let write_key = env::var("FINCH_WRITE_KEY").ok();
    if let Some(key) = &write_key
        && (key.len() < 16
            || !key
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_'))
    {
        return Err("FINCH_WRITE_KEY requires at least 16 characters of [A-Za-z0-9_-]".into());
    }
    let ingress = if let Some(key) = write_key {
        Router::new()
            .route(&format!("/collect/{key}"), collect)
            .route(
                &format!("/collect/{key}/v1/logs"),
                axum::routing::post(otlp::logs),
            )
    } else {
        Router::new()
            .route("/v1/logs", axum::routing::post(otlp::logs))
            .route("/trackweb", collect.clone())
            .route("/api/trackweb", collect)
    };
    let app = ingress
        .layer(CorsLayer::permissive())
        .route(
            "/",
            get(move || async move {
                Html(include_str!("../ui/index.html").replace("__REPLAY_ORIGIN__", &replay_origin))
            }),
        )
        .route("/favicon.svg", get(icon))
        .route(
            "/finch.js",
            get(|| async {
                (
                    [("content-type", "text/javascript")],
                    include_str!("../ui/finch.js"),
                )
            }),
        )
        .route("/health", get(|| async { "ok" }))
        .route(
            "/map.js",
            get(|| async {
                (
                    [("content-type", "text/javascript")],
                    include_str!("../ui/vendor/map.js"),
                )
            }),
        )
        .merge(console)
        .layer(axum::middleware::from_fn(guard))
        .with_state(pool.clone());
    let listener = tokio::net::TcpListener::bind((host, port)).await?;
    let daily = tokio::spawn(digest::run(pool.clone()));
    let mirror = warehouse.map(|w| tokio::spawn(w.run(pool.clone())));
    let worker = tokio::spawn(ops::monitor(pool.clone(), policy));
    println!("TraceFinch http://{} • {}", listener.local_addr()?, path);
    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;
    daily.abort();
    if let Some(m) = mirror {
        m.abort()
    }
    worker.abort();
    pool.close().await;
    Ok(())
}

// Only the loopback console may serve data. SDK collection remains cross-origin.
async fn guard(
    req: axum::extract::Request,
    next: axum::middleware::Next,
) -> Result<axum::response::Response, axum::http::StatusCode> {
    let host = req
        .headers()
        .get("host")
        .and_then(|h| h.to_str().ok())
        .and_then(|s| s.split(':').next());
    if !matches!(host, Some("127.0.0.1" | "localhost")) {
        return Err(axum::http::StatusCode::FORBIDDEN);
    }
    let mut r = next.run(req).await;
    for (k, v) in [
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("referrer-policy", "no-referrer"),
        ("cache-control", "no-store"),
    ] {
        r.headers_mut().insert(k, v.parse().unwrap());
    }
    Ok(r)
}

async fn icon() -> impl axum::response::IntoResponse {
    (
        [("content-type", "image/svg+xml")],
        include_str!("../ui/favicon.svg"),
    )
}
