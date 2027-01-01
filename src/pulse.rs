use crate::*;
use axum::http::StatusCode;
type Reply = Result<Json<Value>, StatusCode>;
fn db(e: sqlx::Error) -> StatusCode {
    eprintln!("analysis: {e}");
    StatusCode::SERVICE_UNAVAILABLE
}
#[derive(Deserialize)]
pub struct Params {
    app: String,
    hours: Option<i64>,
    event: Option<String>,
    platform: Option<String>,
}
const DAY: i64 = 86_400_000;
// A visitor joins once, on the first matching event still retained. The window
// selects entry dates, not activity dates. Only complete UTC days are eligible.
const ENTRY: &str = "WITH entry AS (
 SELECT visitor,min(occurred) AS joined FROM events
 WHERE app=?1 AND visitor IS NOT NULL AND occurred<=?2
 AND (?3='' OR (kind='custom' AND name=?3)) AND (?4='' OR platform=?4)
 GROUP BY visitor HAVING min(occurred)>=?5)";
pub async fn cohorts(State(pool): State<SqlitePool>, Query(p): Query<Params>) -> Reply {
    let now = millis();
    let start = now - p.hours.unwrap_or(720).clamp(1, 2160) * 3600000;
    let event = p.event.unwrap_or_default();
    let platform = p.platform.unwrap_or_default();
    let mut tx = pool.begin().await.map_err(db)?;
    let sql=format!("{ENTRY}, days(d) AS (VALUES(1),(7),(30)), returns AS (
 SELECT DISTINCT entry.visitor,e.occurred/{DAY}-joined/{DAY} AS d FROM entry JOIN events e ON e.app=?1 AND e.visitor=entry.visitor AND e.occurred BETWEEN joined AND ?2)
 SELECT joined/{DAY} AS day,days.d,count(*),sum(joined/{DAY}+days.d<?2/{DAY}),count(returns.visitor) FILTER(WHERE joined/{DAY}+days.d<?2/{DAY})
 FROM entry CROSS JOIN days LEFT JOIN returns ON returns.visitor=entry.visitor AND returns.d=days.d GROUP BY day,days.d ORDER BY day DESC,days.d");
    let rows = sqlx::query_as::<_, (i64, i64, i64, i64, i64)>(&sql)
        .bind(&p.app)
        .bind(now)
        .bind(&event)
        .bind(&platform)
        .bind(start)
        .fetch_all(&mut *tx)
        .await
        .map_err(db)?;
    let sql=format!("{ENTRY}, steps AS (
 SELECT e.visitor,e.session,page,lead(page) OVER(PARTITION BY e.visitor,e.session ORDER BY occurred,id) AS dest
 FROM entry JOIN events e ON e.app=?1 AND e.visitor=entry.visitor AND e.occurred BETWEEN joined AND ?2
 WHERE session IS NOT NULL AND kind='pv' AND page!='')
 SELECT page,dest,count(*),count(DISTINCT visitor) FROM steps WHERE dest IS NOT NULL GROUP BY page,dest ORDER BY 3 DESC,page,dest LIMIT 15");
    let paths = sqlx::query_as::<_, (String, String, i64, i64)>(&sql)
        .bind(&p.app)
        .bind(now)
        .bind(event)
        .bind(platform)
        .bind(start)
        .fetch_all(&mut *tx)
        .await
        .map_err(db)?;
    tx.commit().await.map_err(db)?;
    Ok(Json(json!({"cohorts":rows,"paths":paths})))
}
#[derive(Deserialize)]
pub struct App {
    app: String,
}
const WINDOW: i64 = 300000;
const COUNTS: &str = "SELECT app,count(*) FILTER(WHERE received>=?1),count(*) FILTER(WHERE received<?1) FROM events WHERE received BETWEEN ?2 AND ?3 AND kind='error' GROUP BY app";
pub async fn spikes(pool: &SqlitePool, now: i64) -> Result<Vec<(String, i64, i64)>, sqlx::Error> {
    sqlx::query_as(&format!("{COUNTS} HAVING count(*) FILTER(WHERE received>=?1)>=5 AND count(*) FILTER(WHERE received>=?1)*4>count(*) FILTER(WHERE received<?1)")).bind(now-WINDOW).bind(now-13*WINDOW).bind(now).fetch_all(pool).await
}
async fn evidence(
    pool: &SqlitePool,
    app: &str,
    now: i64,
) -> Result<Vec<(String, i64, i64, i64)>, StatusCode> {
    sqlx::query_as("SELECT version,count(DISTINCT session),count(DISTINCT CASE WHEN kind='error' THEN session END),sum(kind='error') FROM events WHERE app=? AND received BETWEEN ? AND ? GROUP BY version HAVING sum(kind='error')>0 ORDER BY 4 DESC,version LIMIT 10").bind(app).bind(now-WINDOW).bind(now).fetch_all(pool).await.map_err(db)
}
pub async fn explain(State(pool): State<SqlitePool>, Json(p): Json<App>) -> Reply {
    let rows = evidence(&pool, &p.app, millis()).await?;
    if rows.is_empty() {
        return Err(StatusCode::UNPROCESSABLE_ENTITY);
    }
    Ok(Json(json!({"analysis":analytics::model(&rows).await?})))
}
pub async fn live(State(pool): State<SqlitePool>, Query(p): Query<App>) -> Reply {
    let now = millis();
    let (errors,prior):(i64,i64)=sqlx::query_as("SELECT count(*) FILTER(WHERE received>=?),count(*) FILTER(WHERE received<?) FROM events WHERE app=? AND kind='error' AND received BETWEEN ? AND ?").bind(now-WINDOW).bind(now-WINDOW).bind(&p.app).bind(now-13*WINDOW).bind(now).fetch_one(&pool).await.map_err(db)?;
    let series=sqlx::query_as::<_,(i64,i64,i64)>("SELECT (?-received)/60000,count(*),sum(kind='error') FROM events WHERE app=? AND received>? AND received<=? GROUP BY 1 ORDER BY 1 DESC").bind(now).bind(&p.app).bind(now-900000).bind(now).fetch_all(&pool).await.map_err(db)?;
    let recent=sqlx::query_as::<_,(i64,String,String,String,String)>("SELECT received,kind,name,page,version FROM events WHERE app=? AND received>? ORDER BY received DESC,id DESC LIMIT 30").bind(&p.app).bind(now-900000).fetch_all(&pool).await.map_err(db)?;
    let hotspots=sqlx::query_as::<_,(String,String,String,i64)>("SELECT version,page,fingerprint,count(*) FROM events WHERE app=? AND received BETWEEN ? AND ? AND kind='error' GROUP BY version,page,fingerprint ORDER BY 4 DESC LIMIT 5").bind(&p.app).bind(now-WINDOW).bind(now).fetch_all(&pool).await.map_err(db)?;
    Ok(Json(
        json!({"at":now,"errors":errors,"baseline":prior as f64/12.0,"spike":errors>=5&&errors*4>prior,"versions":evidence(&pool,&p.app,now).await?,"hotspots":hotspots,"series":series,"recent":recent}),
    ))
}
