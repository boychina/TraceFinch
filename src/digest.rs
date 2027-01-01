use crate::*;
use axum::http::StatusCode;
const DAY: i64 = 86400000;
#[derive(Deserialize)]
pub struct Request {
    app: String,
}

async fn create(pool: &SqlitePool, app: &str, day: i64) -> Result<Value, sqlx::Error> {
    let start = day * DAY;
    let end = start + DAY;
    let (total,errors,users,affected):(i64,i64,i64,i64)=sqlx::query_as("SELECT count(*),count(*) FILTER(WHERE kind='error'),count(DISTINCT visitor),count(DISTINCT visitor) FILTER(WHERE kind='error') FROM events WHERE app=? AND occurred>=? AND occurred<?").bind(app).bind(start).bind(end).fetch_one(pool).await?;
    let previous: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM events WHERE app=? AND kind='error' AND occurred>=? AND occurred<?",
    )
    .bind(app)
    .bind(start - DAY)
    .bind(start)
    .fetch_one(pool)
    .await?;
    let top=sqlx::query_as::<_,(String,String,String,i64,i64)>("SELECT version,page,platform,count(*),count(DISTINCT session) FROM events WHERE kind='error' AND app=? AND occurred>=? AND occurred<? GROUP BY version,page,platform ORDER BY 5 DESC,4 DESC LIMIT 5").bind(app).bind(start).bind(end).fetch_all(pool).await?;
    let quality:i64=sqlx::query_scalar("SELECT count(*) FROM events JOIN violations ON events.id=event_id WHERE app=? AND occurred>=? AND occurred<?").bind(app).bind(start).bind(end).fetch_one(pool).await?;
    Ok(
        json!({"start":start,"events":total,"errors":errors,"previous":previous,"visitors":users,"affected":affected,"hotspots":top,"invalid":quality}),
    )
}
pub async fn daily(
    State(pool): State<SqlitePool>,
    Query(p): Query<Request>,
) -> Result<Json<Value>, StatusCode> {
    let day = millis() / DAY;
    let today = create(&pool, &p.app, day)
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    let history: Vec<String> =
        sqlx::query_scalar("SELECT report FROM digests WHERE app=? ORDER BY day DESC LIMIT 30")
            .bind(&p.app)
            .fetch_all(&pool)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    let reports: Vec<Value> = history
        .iter()
        .filter_map(|s| serde_json::from_str(s).ok())
        .collect();
    Ok(Json(json!({"today":today,"history":reports})))
}
async fn archive(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    let day = millis() / DAY - 1;
    let apps:Vec<String>=sqlx::query_scalar("SELECT app FROM applications a WHERE NOT EXISTS(SELECT 1 FROM digests d WHERE a.app=d.app AND day=?)").bind(day).fetch_all(pool).await?;
    for app in apps {
        let mut report = create(pool, &app, day).await?;
        if env::var("FINCH_AI_DAILY").as_deref() == Ok("1")
            && report["errors"].as_i64().unwrap_or(0) > 0
        {
            let evidence=sqlx::query_as::<_,(String,i64,i64,i64)>("SELECT version,count(DISTINCT session),count(DISTINCT CASE WHEN kind='error' THEN session END),count(*) FILTER(WHERE kind='error') FROM events WHERE app=? AND occurred>=? AND occurred<? GROUP BY version ORDER BY 4 DESC LIMIT 20")
 .bind(&app).bind(day*DAY).bind((day+1)*DAY).fetch_all(pool).await?;
            report["analysis"] = match analytics::model(&evidence).await {
                Ok(text) => json!(text),
                Err(_) => json!("AI 不可用，保留本地统计"),
            };
        }
        sqlx::query("INSERT OR IGNORE INTO digests VALUES(?,?,?)")
            .bind(app)
            .bind(day)
            .bind(report.to_string())
            .execute(pool)
            .await?;
    }
    sqlx::query("DELETE FROM digests WHERE day<=?")
        .bind(day - 30)
        .execute(pool)
        .await?;
    Ok(())
}
pub async fn run(pool: SqlitePool) {
    loop {
        if let Err(e) = archive(&pool).await {
            eprintln!("digest: {e}")
        }
        tokio::time::sleep(Duration::from_secs(60)).await;
    }
}
