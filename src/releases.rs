use crate::*;
use axum::http::StatusCode as Code;
use sqlx::Row;

// Values are milliseconds, except for unitless CLS. Do not mix resource and HTTP timings.
pub fn samples(e: &Value) -> Vec<(&'static str, f64)> {
    let mut values = Vec::new();
    let mut read = |key: &str, name: &'static str| {
        if let Some(v) = e[key]
            .as_f64()
            .or_else(|| e[key].as_str()?.parse().ok())
            .filter(|n| n.is_finite() && *n >= 0.0)
        {
            values.push((name, v));
        }
    };
    for k in [
        "loadon", "tti", "ttfb", "fmp", "dns", "tcp", "lcp", "inp", "cls", "fcp",
    ] {
        read(k, k)
    }
    match e["eventId"].as_str() {
        Some("resource") => read("duration", "resource"),
        Some("server") => read("duration", "server"),
        _ => {}
    }
    values
}
#[derive(Deserialize)]
pub struct Options {
    app: String,
    hours: Option<i64>,
    baseline: Option<String>,
    target: Option<String>,
}
fn db(e: sqlx::Error) -> Code {
    eprintln!("release query: {e}");
    Code::INTERNAL_SERVER_ERROR
}
pub async fn compare(
    State(pool): State<SqlitePool>,
    Query(p): Query<Options>,
) -> Result<Json<Value>, Code> {
    let end = millis();
    let start = end - p.hours.unwrap_or(24).clamp(1, 720) * 3600000;
    let mut tx = pool.begin().await.map_err(db)?;
    let versions=sqlx::query_as::<_,(String,i64,i64)>("SELECT version,count(DISTINCT session),count(DISTINCT CASE WHEN kind='error' THEN session END)
 FROM events WHERE app=? AND occurred BETWEEN ? AND ? GROUP BY version ORDER BY version='', min(occurred) DESC,version").bind(&p.app).bind(start).bind(end).fetch_all(&mut *tx).await.map_err(db)?;
    let target = p
        .target
        .or_else(|| versions.first().map(|r| r.0.clone()))
        .unwrap_or_default();
    let baseline = p.baseline.or_else(|| {
        versions
            .iter()
            .find(|r| r.0 != target && !r.0.is_empty())
            .map(|r| r.0.clone())
    });
    if baseline.as_ref() == Some(&target)
        || (!versions.is_empty() && !versions.iter().any(|r| r.0 == target))
        || baseline
            .as_ref()
            .is_some_and(|b| !versions.iter().any(|r| &r.0 == b))
    {
        return Err(Code::BAD_REQUEST);
    }
    let stats=sqlx::query("WITH samples AS (
 SELECT version,metric,value,row_number() OVER w AS pos,count(*) OVER(PARTITION BY version,metric) AS n
 FROM timings JOIN events ON events.id=timings.event_id
 WHERE app=? AND occurred BETWEEN ? AND ? AND version IN (?,?)
 WINDOW w AS (PARTITION BY version,metric ORDER BY value))
 SELECT version,metric,n,min(value) FILTER(WHERE pos*100>=n*50),min(value) FILTER(WHERE pos*100>=n*75),
 min(value) FILTER(WHERE pos*100>=n*95) FROM samples GROUP BY version,metric,n ORDER BY metric,version")
 .bind(&p.app).bind(start).bind(end).bind(&target).bind(&baseline).fetch_all(&mut *tx).await.map_err(db)?;
    let mut metrics = json!({});
    for row in stats {
        let metric = row.get::<String, _>(1);
        let side = if row.get::<String, _>(0) == target {
            "target"
        } else {
            "baseline"
        };
        metrics[&metric][side] = json!({"n":row.get::<i64,_>(2),"p50":row.get::<f64,_>(3),"p75":row.get::<f64,_>(4),"p95":row.get::<f64,_>(5)});
    }
    for pair in metrics.as_object_mut().unwrap().values_mut() {
        let current = &pair["target"];
        let previous = &pair["baseline"];
        if let (Some(now), Some(old)) = (current["p75"].as_f64(), previous["p75"].as_f64())
            && old > 0.0
        {
            let enough = current["n"].as_i64().unwrap_or_default() >= 20
                && previous["n"].as_i64().unwrap_or_default() >= 20;
            pair["regression"] = json!(enough && now >= old * 1.2);
            pair["delta"] = json!(now / old - 1.0);
        }
    }
    let mut issues = Vec::new();
    if baseline.is_some() && !target.is_empty() {
        let rows=sqlx::query_as::<_,(String,i64,i64,String)>("SELECT e.fingerprint,count(*),count(DISTINCT e.session),min(e.page) FROM events e
 WHERE e.app=?1 AND e.occurred BETWEEN ?2 AND ?3 AND e.kind='error' AND e.version=?4
 AND NOT EXISTS(SELECT 1 FROM events b WHERE b.app=?1 AND b.kind='error' AND b.version=?5 AND b.fingerprint=e.fingerprint AND b.occurred BETWEEN ?2 AND ?3)
 GROUP BY e.fingerprint ORDER BY 3 DESC,2 DESC,1 LIMIT 20").bind(&p.app).bind(start).bind(end).bind(&target).bind(&baseline).fetch_all(&mut *tx).await.map_err(db)?;
        issues = rows;
    }
    tx.commit().await.map_err(db)?;
    Ok(Json(
        json!({"versions":versions,"target":target,"baseline":baseline,"metrics":metrics,"newIssues":issues}),
    ))
}
