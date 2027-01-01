// SQLite owns the event log. A durable outbox feeds an optional ClickHouse replica.
use crate::*;
use axum::http::StatusCode;
use sqlx::Row;
type Error = Box<dyn std::error::Error + Send + Sync>;

#[derive(Clone)]
pub struct Warehouse {
    client: reqwest::Client,
    url: String,
    table: String,
}
impl Warehouse {
    pub async fn open(pool: &SqlitePool) -> Result<Option<Self>, Error> {
        let Ok(url) = env::var("FINCH_CH_URL") else {
            return Ok(None);
        };
        let parsed = reqwest::Url::parse(&url)?;
        if parsed.scheme() != "https"
            && !(parsed.scheme() == "http"
                && matches!(
                    parsed.host_str(),
                    Some("localhost" | "127.0.0.1" | "clickhouse")
                ))
        {
            return Err("ClickHouse requires HTTPS or local endpoint".into());
        }
        let team = env::var("FINCH_TEAM").unwrap_or("default".into());
        if !team.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
            return Err("Invalid warehouse namespace".into());
        }
        let table = format!("tracefinch_{}", team.replace('-', "_"));
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(30))
            .build()?;
        let mut tx = pool.begin_with("BEGIN IMMEDIATE").await?;
        let installed: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='ch_queue'",
        )
        .fetch_one(&mut *tx)
        .await?;
        if installed == 0 {
            sqlx::raw_sql("CREATE TABLE ch_queue(seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id INTEGER NOT NULL,removed INTEGER NOT NULL);
 CREATE TRIGGER ch_add AFTER INSERT ON events BEGIN INSERT INTO ch_queue(event_id,removed) VALUES(new.id,0); END;
 CREATE TRIGGER ch_remove AFTER DELETE ON events BEGIN INSERT INTO ch_queue(event_id,removed) VALUES(old.id,1); END;
 INSERT INTO ch_queue(event_id,removed) SELECT id,0 FROM events;").execute(&mut *tx).await?;
        }
        tx.commit().await?;
        Ok(Some(Self { client, url, table }))
    }
    async fn send(&self, sql: &str, body: String) -> Result<String, Error> {
        let mut r = self
            .client
            .post(&self.url)
            .query(&[("query", sql)])
            .header(reqwest::header::CONTENT_LENGTH, body.len())
            .body(body);
        if let Ok(user) = env::var("FINCH_CH_USER") {
            r = r.basic_auth(user, env::var("FINCH_CH_PASSWORD").ok())
        }
        let result = r.send().await?.error_for_status()?.text().await?;
        if result.contains("DB::Exception") {
            return Err("database error".into());
        }
        Ok(result)
    }
    async fn drain(&self, pool: &SqlitePool) -> Result<(), Error> {
        let table = &self.table;
        self.send(&format!("CREATE TABLE IF NOT EXISTS {table} (id UInt64, seq UInt64, removed UInt8, app String, kind String, version String, occurred Int64) ENGINE=ReplacingMergeTree(seq) ORDER BY id"),String::new()).await?;
        loop {
            let rows=sqlx::query("SELECT q.seq,q.event_id,q.removed,e.app,e.kind,e.version,e.occurred FROM ch_queue q LEFT JOIN events e ON e.id=q.event_id ORDER BY q.seq LIMIT 5000").fetch_all(pool).await?;
            if rows.is_empty() {
                return Ok(());
            }
            let mut body = String::new();
            let mut seq = 0;
            for row in rows {
                seq = row.get::<i64, _>(0);
                let app = row.get::<Option<String>, _>(3);
                let removed = row.get::<bool, _>(2) || app.is_none();
                let record = json!({"id":row.get::<i64,_>(1),"seq":seq,"removed":u8::from(removed),"app":app.unwrap_or_default(),"kind":row.get::<Option<String>,_>(4).unwrap_or_default(),"version":row.get::<Option<String>,_>(5).unwrap_or_default(),"occurred":row.get::<Option<i64>,_>(6).unwrap_or(0)});
                body.push_str(&record.to_string());
                body.push('\n');
            }
            self.send(&format!("INSERT INTO {table} FORMAT JSONEachRow"), body)
                .await?;
            sqlx::query("DELETE FROM ch_queue WHERE seq<=?")
                .bind(seq)
                .execute(pool)
                .await?;
        }
    }
    pub async fn run(self, pool: SqlitePool) {
        loop {
            if self.drain(&pool).await.is_err() {
                eprintln!("ClickHouse sync failed; retaining outbox for retry")
            }
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    }
}
#[derive(Deserialize)]
pub struct Filter {
    app: String,
    hours: Option<i64>,
    breakdown: Option<String>,
}
pub async fn totals(
    State(pool): State<SqlitePool>,
    axum::Extension(ch): axum::Extension<Option<Warehouse>>,
    Query(p): Query<Filter>,
) -> Result<Json<Value>, StatusCode> {
    let Some(ch) = ch else {
        return Ok(Json(json!({"enabled":false})));
    };
    let pending: i64 = sqlx::query_scalar("SELECT count(*) FROM ch_queue")
        .fetch_one(&pool)
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    let hex: String = p
        .app
        .as_bytes()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let now = millis();
    let start = now - p.hours.unwrap_or(24).clamp(1, 720) * 3600000;
    let sql = if p.breakdown.as_deref() == Some("version") {
        format!(
            "SELECT version, count() AS total, countIf(kind='error') AS errors, round(100*errors/total,2) AS rate FROM {} FINAL WHERE removed=0 AND app=unhex('{hex}') AND occurred BETWEEN {start} AND {now} GROUP BY version ORDER BY total DESC LIMIT 100 FORMAT JSON",
            ch.table
        )
    } else {
        format!(
            "SELECT kind, count() AS total FROM {} FINAL WHERE removed=0 AND app=unhex('{hex}') AND occurred BETWEEN {start} AND {now} GROUP BY kind ORDER BY total DESC FORMAT JSON",
            ch.table
        )
    };
    let result = ch
        .send(&sql, String::new())
        .await
        .map_err(|_| StatusCode::BAD_GATEWAY)?;
    let rows: Value = serde_json::from_str(&result).map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok(Json(
        json!({"enabled":true,"pending":pending,"rows":rows["data"]}),
    ))
}
