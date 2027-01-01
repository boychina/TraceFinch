use crate::*;
use axum::http::StatusCode;
use sqlx::Row;
type Response = Result<Json<Value>, StatusCode>;
fn fail(e: sqlx::Error) -> StatusCode {
    eprintln!("{e}");
    StatusCode::INTERNAL_SERVER_ERROR
}
pub async fn apps(State(pool): State<SqlitePool>) -> Response {
    let items: Vec<String> = sqlx::query_scalar("SELECT app FROM applications ORDER BY app")
        .fetch_all(&pool)
        .await
        .map_err(fail)?;
    Ok(Json(json!(items)))
}
#[derive(Deserialize)]
pub struct Filter {
    app: String,
    hours: Option<i64>,
    session: Option<String>,
    kind: Option<String>,
    before: Option<i64>,
    message: Option<String>,
    fingerprint: Option<String>,
    visitor: Option<String>,
    version: Option<String>,
    name: Option<String>,
    platform: Option<String>,
    page: Option<String>,
    pulse_at: Option<i64>,
}
impl Filter {
    fn window(&self) -> (i64, i64) {
        let width = match self.hours {
            Some(168) => 25_200_000,
            Some(720) => 108_000_000,
            _ => 3600000,
        };
        (millis() - 24 * width, width)
    }
}
pub async fn report(State(pool): State<SqlitePool>, Query(f): Query<Filter>) -> Response {
    let (start, width) = f.window();
    let mut tx = pool.begin().await.map_err(fail)?;
    macro_rules! read {
        ($query:expr) => {
            sqlx::query($query)
                .bind(&f.app)
                .bind(start)
                .bind(start + 24 * width)
                .bind(width)
        };
    }
    let s=read!("SELECT count(*),count(*) FILTER(WHERE kind='pv'),count(DISTINCT visitor) FILTER(WHERE kind='pv'),count(DISTINCT session),count(*) FILTER(WHERE kind='error') FROM events WHERE app=?1 AND occurred BETWEEN ?2 AND ?3 AND ?4>0").fetch_one(&mut *tx).await.map_err(fail)?;
    let totals: Vec<i64> = (0..5).map(|i| s.get(i)).collect();

    let mut series = [[0i64; 24]; 5];
    for row in read!("SELECT min(23,(occurred-?2)/?4),count(*),count(*) FILTER(WHERE kind='pv'),
        count(DISTINCT visitor) FILTER(WHERE kind='pv'),count(DISTINCT session),count(*) FILTER(WHERE kind='error')
        FROM events WHERE app=?1 AND occurred BETWEEN ?2 AND ?3 GROUP BY 1").fetch_all(&mut *tx).await.map_err(fail)?{
        let bucket=row.get::<i64,_>(0) as usize;
        for (i,values) in series.iter_mut().enumerate(){values[bucket]=row.get(i+1);}
    }
    let trend = series[0];
    let mut groups = json!({});
    for (key, col, cond) in [
        ("pages", "page", "kind='pv'"),
        ("issues", "message", "kind='error'"),
        ("types", "kind", "1"),
        ("sessions", "session", "session IS NOT NULL"),
    ] {
        let sort = if key == "sessions" {
            "max(occurred)"
        } else {
            "count(*)"
        };
        let sql = format!(
            "SELECT {col},count(*),count(DISTINCT visitor),max(occurred) FROM events WHERE app=?1 AND occurred BETWEEN ?2 AND ?3 AND ?4>0 AND {cond} GROUP BY 1 ORDER BY {sort} DESC LIMIT 30"
        );
        let rows = read!(&sql).fetch_all(&mut *tx).await.map_err(fail)?;
        groups[key]=Value::Array(rows.iter().map(|r|json!({"label":r.get::<String,_>(0),"count":r.get::<i64,_>(1),"users":r.get::<i64,_>(2),"last":r.get::<i64,_>(3)})).collect());
    }
    let enabled: bool = sqlx::query_scalar("SELECT enabled FROM applications WHERE app=?")
        .bind(&f.app)
        .fetch_optional(&mut *tx)
        .await
        .map_err(fail)?
        .ok_or(StatusCode::NOT_FOUND)?;
    let q=sqlx::query("SELECT count(*) FILTER(WHERE visitor IS NULL),count(*) FILTER(WHERE session IS NULL),count(*) FILTER(WHERE uid IS NULL),count(*) FILTER(WHERE kind='pv' AND page=''), max(received) FROM events WHERE app=? AND occurred BETWEEN ? AND ?")
        .bind(&f.app).bind(start).bind(start+24*width).fetch_one(&mut *tx).await.map_err(fail)?;
    let quality = json!({"missingVisitor":q.get::<i64,_>(0),"missingSession":q.get::<i64,_>(1),"missingUid":q.get::<i64,_>(2),"missingPage":q.get::<i64,_>(3),"last":q.get::<Option<i64>,_>(4)});
    tx.commit().await.map_err(fail)?;
    Ok(Json(
        json!({ "enabled":enabled,"quality":quality,"totals":totals,"trend":trend,"series":series,"start":start,"width":width,"groups":groups}),
    ))
}
#[derive(sqlx::FromRow, serde::Serialize)]
struct Event {
    id: i64,
    kind: String,
    name: String,
    session: Option<String>,
    page: String,
    message: String,
    version: String,
    occurred: i64,
    received: i64,
    visitor: Option<String>,
    platform: String,
    stack: String,
    recorded: bool,
    fingerprint: String,
}
pub async fn events(State(pool): State<SqlitePool>, Query(f): Query<Filter>) -> Response {
    let timeline = f.session.is_some() || f.visitor.is_some();
    let order = if timeline {
        "(occurred,id) > (coalesce((SELECT occurred FROM events WHERE app=?1 AND id=?9),0),?9) ORDER BY occurred,id"
    } else {
        "id<?9 ORDER BY id DESC"
    };
    let (clock, start, end) = if let Some(at) = f.pulse_at {
        let at = at.clamp(0, millis());
        ("received", at - 300_000, at)
    } else {
        ("occurred", f.window().0, millis())
    };
    let sql = format!(
        "SELECT *,EXISTS(SELECT 1 FROM recordings WHERE event_id=events.id) AS recorded
       FROM events WHERE app=?1 AND {clock} BETWEEN ?2 AND ?3 AND (?4 IS NULL OR session=?4)
       AND (?5 IS NULL OR kind=?5) AND (?6 IS NULL OR message=?6) AND (?7 IS NULL OR fingerprint=?7)
       AND (?8 IS NULL OR visitor=?8) AND (?10 IS NULL OR version=?10) AND (?11 IS NULL OR name=?11) AND (?12 IS NULL OR platform=?12) AND (?13 IS NULL OR page=?13) AND {order} LIMIT 50"
    );
    let rows = sqlx::query_as::<_, Event>(&sql)
        .bind(&f.app)
        .bind(start)
        .bind(end)
        .bind(&f.session)
        .bind(&f.kind)
        .bind(&f.message)
        .bind(&f.fingerprint)
        .bind(&f.visitor)
        .bind(f.before.unwrap_or(if timeline { 0 } else { i64::MAX }))
        .bind(&f.version)
        .bind(&f.name)
        .bind(&f.platform)
        .bind(&f.page)
        .fetch_all(&pool)
        .await
        .map_err(fail)?;
    Ok(Json(json!(rows)))
}
