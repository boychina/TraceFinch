use crate::*;
use axum::http::StatusCode;
use std::collections::HashSet;

#[derive(Clone)]
pub struct Policy {
    pub days: i64,
    pub threshold: i64,
    pub webhook: Option<String>,
    pub interval: u64,
}
impl Policy {
    pub fn read() -> Result<Self, Box<dyn std::error::Error>> {
        let days = env::var("FINCH_RETENTION_DAYS")
            .unwrap_or("0".into())
            .parse()?;
        let threshold = env::var("FINCH_ERROR_LIMIT")
            .unwrap_or("10".into())
            .parse()?;
        let interval = env::var("FINCH_CHECK_SECONDS")
            .unwrap_or("60".into())
            .parse()?;
        if !(0..=36500).contains(&days) || threshold < 1 || !(1..=3600).contains(&interval) {
            return Err("Invalid retention, alert threshold or interval".into());
        }
        let webhook = env::var("FINCH_WEBHOOK").ok();
        if let Some(url) = &webhook {
            let parsed = reqwest::Url::parse(url)?;
            if parsed.scheme() != "https"
                && !(parsed.scheme() == "http" && parsed.host_str() == Some("127.0.0.1"))
            {
                return Err("Webhook requires HTTPS or loopback".into());
            }
        }
        Ok(Self {
            days,
            threshold,
            webhook,
            interval,
        })
    }
}

pub async fn monitor(pool: SqlitePool, p: Policy) {
    let mut elevated = HashSet::new();
    let mut active = HashSet::new();
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(8))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .expect("HTTP client");
    loop {
        if p.days > 0 {
            let cutoff = millis() - p.days * 86400000;
            loop {
                match sqlx::query("DELETE FROM events WHERE id IN (SELECT id FROM events WHERE received<? ORDER BY received LIMIT 1000)").bind(cutoff).execute(&pool).await{
                    Ok(r) if r.rows_affected()==1000=>tokio::task::yield_now().await,
                    Ok(_)=>break,
                    Err(e)=>{eprintln!("retention: {e}");break}
                }
            }
        }
        if let Some(url) = &p.webhook {
            if env::var("FINCH_SPIKE_ALERTS").as_deref() == Ok("1")
                && let Ok(rows) = pulse::spikes(&pool, millis()).await
            {
                elevated.retain(|app| rows.iter().any(|r| &r.0 == app));
                for (app, errors, prior) in rows {
                    let body = json!({"type":"spike","app":app,"errors":errors,"baseline":prior as f64/12.0,"windowSeconds":300});
                    if !elevated.contains(&app)
                        && client
                            .post(url)
                            .json(&body)
                            .send()
                            .await
                            .is_ok_and(|r| r.status().is_success())
                    {
                        elevated.insert(app);
                    }
                }
            }
            match sqlx::query_as::<_,(String,i64)>("SELECT app,count(*) FROM events WHERE received>=? AND kind='error' GROUP BY app HAVING count(*)>=?").bind(millis()-300000).bind(p.threshold).fetch_all(&pool).await{
                Ok(rows)=>{
                    active.retain(|app|rows.iter().any(|r|&r.0==app));
                    for (app,count) in rows{
                        if active.contains(&app){continue}
                        let body=json!({"app":app,"errors":count,"threshold":p.threshold,"windowSeconds":300});
                        if client.post(url).json(&body).send().await.is_ok_and(|r|r.status().is_success()){active.insert(app);}
                        else{eprintln!("Alert delivery failed; retrying on next check")}
                    }
                }
                Err(e)=>eprintln!("alerts: {e}")
            }
        }
        tokio::time::sleep(Duration::from_secs(p.interval)).await;
    }
}

#[derive(Deserialize)]
pub struct App {
    app: String,
}
pub async fn health(
    State(pool): State<SqlitePool>,
    axum::Extension(p): axum::Extension<Policy>,
    Query(a): Query<App>,
) -> Result<Json<Value>, StatusCode> {
    let errors: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM events WHERE app=? AND received>=? AND kind='error'",
    )
    .bind(a.app)
    .bind(millis() - 300000)
    .fetch_one(&pool)
    .await
    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    Ok(Json(
        json!({"errors":errors,"threshold":p.threshold,"days":p.days,"webhook":p.webhook.is_some()}),
    ))
}
